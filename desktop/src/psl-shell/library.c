// SPDX-License-Identifier: BSL-1.0
/*
 * library.c - the library (05-shell.md 9.1): all applications on pages of 5 x 3. It has no plate, the
 * icons and names float in front of whatever is behind them. The hand pulls the pages sideways;
 * holding an icon begins editing.
 */
#define _GNU_SOURCE
#include "sway.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

#define W 1128.0
#define H 880.0
#define COLS 5
#define ROWS 3
#define PER_PAGE (COLS * ROWS)
#define GRID_X 168.0
#define GRID_Y 229.0
#define STEP_X 168.0
#define STEP_Y 144.0
#define CELL_W 120.0
#define CELL_H 134.0
#define ICON_Y 44.0
#define ICON_D 88.0
#define NAME_Y 109.0
#define PAGE_W 960.0  // from one page to the next: the neighbours are just out of the panel
#define FADE 100.0    // icons that leave the five columns are gone after this distance
#define TOP 176.0     // middle of the top row
#define SIDE 134.0     // from its middle to the buttons in it, or as far as the line between them needs
#define DOTS_Y 700.0
#define CLOSE_Y 772.0

#define SLIDE 0.32     // s until a page has settled
#define FLICK 500.0    // dp/s, turns the page also after a short way
#define PULL 0.1       // of a page, turns it as well
#define DECIDE 0.3     // s after the first connection

static const struct ui_text name_style = {.size = 13, .weight = 600, .align = UI_CENTER};

static bool edit;
static int page;       // that is in view, or will be when the grid has settled
static double pos;     // where the grid is now, in pages
static double from, t0; // of the movement
static double pull_from, pull_dx, pull_t, pull_speed; // of the hand
static bool pulled;
static int slide_timer, dots_timer;
static double top_side; // where the buttons of the top row have been drawn
static bool by_itself; // it opens, or has opened, because no window was there (10.1)

static void draw(struct panel *p, cairo_t *cr);
static void click(struct panel *p, const char *region, double x, double y);
static void hold(struct panel *p, const char *region, double x, double y);
static void drag(struct panel *p, const char *region, enum ui_phase phase, double x, double y, double dx, double dy);
static void shown(struct panel *p, bool on, const char *why);

static struct panel library = {.id = "library", .kind = "library", .w = W, .h = H, .draw = draw, .click = click,
                               .hold = hold, .drag = drag, .shown = shown};

/*
 * Buttons for applications, also used by the dock.
 */

void
app_region(char out[32], const char *prefix, const char *id)
{
	char all[96];
	copy_str(all, sizeof(all), prefix);
	copy_str(all + strlen(all), sizeof(all) - strlen(all), id);
	copy_str(out, 32, all);
	if (strcmp(out, all) != 0) {
		unsigned hash = 2166136261u;
		for (const unsigned char *c = (const unsigned char *)id; *c; c++) {
			hash = (hash ^ *c) * 16777619u;
		}
		copy_str(out, 32 - 9, all);
		snprintf(out + strlen(out), 10, "~%08x", hash);
	}
}

struct app *
app_of_region(const char *region, const char *prefix)
{
	if (strncmp(region, prefix, strlen(prefix)) != 0) {
		return NULL;
	}
	for (int i = 0; i < napps; i++) {
		char name[32];
		app_region(name, prefix, apps[i].id);
		if (!strcmp(name, region)) {
			return &apps[i];
		}
	}
	return NULL;
}

static void
disc(cairo_t *cr, double cx, double cy, double r, uint32_t rgb, double alpha)
{
	cairo_new_sub_path(cr);
	cairo_arc(cr, cx, cy, r, 0, 2 * M_PI);
	ui_color(cr, rgb, alpha);
	cairo_fill(cr);
}

#define SOON 0.5 // s: most windows are there before that, and then nothing says that they are still to come

static struct
{
	char app[64], win[32];
	double since;
} coming[MAX_WINS]; // the applications whose windows are awaited, in all spaces
static int ncoming;

static void
look_who_comes(void)
{
	int n = 0;
	for (int i = 0; i < ncoming; i++) {
		const char *win = app_awaits(coming[i].app);
		if (win && !strcmp(win, coming[i].win)) {
			coming[n++] = coming[i];
		}
	}
	ncoming = n;
	for (int i = 0; i < napps && ncoming < MAX_WINS; i++) {
		const char *win = app_awaits(apps[i].id);
		bool known = !win;
		for (int k = 0; k < n && !known; k++) {
			known = !strcmp(coming[k].app, apps[i].id);
		}
		if (!known) {
			copy_str(coming[ncoming].app, sizeof(coming[0].app), apps[i].id);
			copy_str(coming[ncoming].win, sizeof(coming[0].win), win);
			coming[ncoming++].since = ui_now();
		}
	}
}

// How long it takes until its icon says that it is opening. A timer may be a little early.
static double
says_so_in(int i)
{
	double left = coming[i].since + SOON - ui_now();
	return left > 0.02 ? left : 0;
}

static bool
says_opening(const struct app *a)
{
	for (int i = 0; i < ncoming; i++) {
		if (!strcmp(coming[i].app, a->id)) {
			return a->starting && says_so_in(i) <= 0;
		}
	}
	return a->starting && ui_offline;
}

void
app_draw(cairo_t *cr, const struct app *a, double cx, double cy, double d, bool hot, bool down)
{
	cairo_save(cr);
	if (down) {
		cairo_translate(cr, cx, cy);
		cairo_scale(cr, 0.95, 0.95);
		cairo_translate(cr, -cx, -cy);
	}
	ui_app_icon(cr, a->icon, a->name, cx, cy, d);
	if (says_opening(a)) {
		int on = (int)fmod(ui_now() / OPENING_STEP, 3);
		double w = d * 0.62, h = d * 0.24, y = cy + d * 0.27;
		disc(cr, cx, cy, d / 2 + 0.5, UI_PLATE, 0.5);
		ui_box(cr, cx - w / 2, y - h / 2, w, h, h / 2, UI_PLATE, 0.95);
		for (int i = 0; i < 3; i++) {
			disc(cr, cx + (i - 1) * d * 0.17, y, d * 0.048, UI_TEXT, i == on ? 1 : 0.35);
		}
	}
	if (hot || down) {
		double r = d / 2 + UI_RING_W;
		ui_ring(cr, cx - r, cy - r, 2 * r, 2 * r, r);
	}
	cairo_restore(cr);
}

/*
 * Text without a plate: white with a soft dark halo, readable in front of a white wall as well as at night. The halo
 * takes some time to make, so the pictures are kept.
 */

#define HALO 9.0 // dp around the text
static struct label
{
	char text[128];
	double w, k; // width of the column (dp), pixels per dp
	struct ui_text style;
	cairo_surface_t *picture;
	unsigned long used;
} labels[64];
static unsigned long label_uses;

// Each value becomes the mean of those within r of it. step: from one value to the next.
static void
blur_line(unsigned char *px, int n, int step, int r)
{
	unsigned char line[4096];
	int sum = 0;
	n = n > (int)sizeof(line) ? (int)sizeof(line) : n;
	for (int i = 0; i < n; i++) {
		line[i] = px[i * step];
	}
	for (int i = -r; i < n; i++) {
		sum += i + r < n ? line[i + r] : 0;
		sum -= i - r - 1 >= 0 ? line[i - r - 1] : 0;
		if (i >= 0) {
			px[i * step] = (unsigned char)(sum / (2 * r + 1));
		}
	}
}

static cairo_surface_t *
make_halo(const struct label *l, int w, int h, double cy)
{
	cairo_surface_t *s = cairo_image_surface_create(CAIRO_FORMAT_A8, w, h);
	cairo_t *cr = cairo_create(s);
	cairo_scale(cr, l->k, l->k);
	ui_text_mid(cr, l->text, HALO, cy, l->w, l->style);
	cairo_destroy(cr);
	cairo_surface_flush(s);
	unsigned char *px = cairo_image_surface_get_data(s);
	int stride = cairo_image_surface_get_stride(s), r = (int)lround(1.6 * l->k);
	for (int pass = 0; px && pass < 3; pass++) {
		for (int y = 0; y < h; y++) {
			blur_line(px + y * stride, w, 1, r);
		}
		for (int x = 0; x < w; x++) {
			blur_line(px + x, h, stride, r);
		}
	}
	for (int y = 0; px && y < h; y++) {
		for (int x = 0; x < w; x++) {
			int v = px[y * stride + x] * 3;
			px[y * stride + x] = (unsigned char)(v > 255 ? 255 : v);
		}
	}
	cairo_surface_mark_dirty(s);
	return s;
}

static struct label *
label_get(const char *text, double w, struct ui_text style, double k)
{
	struct label *l = &labels[0];
	for (size_t i = 0; i < sizeof(labels) / sizeof(labels[0]); i++) {
		struct label *c = &labels[i];
		if (c->picture && !strcmp(c->text, text) && c->w == w && c->k == k && c->style.size == style.size && c->style.lines == style.lines) {
			c->used = ++label_uses;
			return c;
		}
		l = c->used < l->used ? c : l;
	}
	if (l->picture) {
		cairo_surface_destroy(l->picture);
	}
	*l = (struct label){.w = w, .k = k, .style = style, .used = ++label_uses};
	copy_str(l->text, sizeof(l->text), text);
	double high = ui_text_height(text, w, style) + 2 * HALO;
	int pw = (int)ceil((w + 2 * HALO) * k), ph = (int)ceil(high * k);
	cairo_surface_t *halo = make_halo(l, pw, ph, high / 2);
	l->picture = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, pw, ph);
	cairo_t *cr = cairo_create(l->picture);
	ui_color(cr, 0x0B1211, 0.72);
	cairo_mask_surface(cr, halo, 0, 0);
	cairo_scale(cr, k, k);
	ui_text_mid(cr, text, HALO, high / 2, w, style);
	cairo_destroy(cr);
	cairo_surface_destroy(halo);
	return l;
}

// Centred at cx, cy in a column of width w.
static void
float_text(cairo_t *cr, const char *text, double cx, double cy, double w, struct ui_text style, double alpha)
{
	double k = 1, none = 0;
	cairo_user_to_device_distance(cr, &k, &none);
	struct label *l = label_get(text, w, style, k);
	cairo_user_to_device(cr, &cx, &cy);
	cairo_save(cr);
	cairo_identity_matrix(cr);
	cairo_set_source_surface(cr, l->picture, round(cx - cairo_image_surface_get_width(l->picture) / 2.0),
	                         round(cy - cairo_image_surface_get_height(l->picture) / 2.0));
	cairo_paint_with_alpha(cr, alpha);
	cairo_restore(cr);
}

/*
 * The pages.
 */

// The applications in their order; while editing, those that were taken off follow, so that they can come back.
static int
items(struct app **out)
{
	int n = 0;
	for (int i = 0; i < napps; i++) {
		if (!apps[i].hidden) {
			out[n++] = &apps[i];
		}
	}
	for (int i = 0; edit && i < napps; i++) {
		if (apps[i].hidden && !list_has(settings.hide, apps[i].id)) {
			out[n++] = &apps[i];
		}
	}
	return n;
}

static int
pages(void)
{
	struct app *all[MAX_APPS];
	int n = items(all);
	return n > PER_PAGE ? (n + PER_PAGE - 1) / PER_PAGE : 1;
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
	if (slide_timer) {
		panel_redraw_region(&library, "grid");
	} else {
		panel_redraw(&library); // also the buttons to the other pages
	}
}

static void
settle(int where)
{
	int last = pages() - 1;
	page = where < 0 ? 0 : where > last ? last : where;
	from = pos;
	t0 = ui_now();
	ui_timer_stop(&slide_timer);
	slide(NULL);
}

static void
stop_moving(void)
{
	int last = pages() - 1;
	ui_timer_stop(&slide_timer);
	pulled = false;
	page = page > last ? last : page;
	pos = page;
}

static void
drag(struct panel *p, const char *region, enum ui_phase phase, double x, double y, double dx, double dy)
{
	(void)region; // it may have begun on an icon
	(void)x;
	(void)y;
	(void)dy;
	double now = ui_now(), last = pages() - 1;
	if (phase == UI_BEGIN) {
		ui_timer_stop(&slide_timer);
		pulled = true;
		pull_from = pos + dx / PAGE_W; // after a long press the hand has come some way already (8.3)
		pull_dx = dx;
		pull_t = now;
		pull_speed = 0;
	}
	if (!pulled) {
		return;
	}
	if (now - pull_t > 0.005) {
		pull_speed = 0.5 * pull_speed + 0.5 * (dx - pull_dx) / (now - pull_t);
		pull_dx = dx;
		pull_t = now;
	}
	pos = pull_from - dx / PAGE_W;
	pos = pos < 0 ? pos / 3 : pos > last ? last + (pos - last) / 3 : pos; // nothing is there: it follows less
	panel_redraw_region(p, "grid");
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
 * Drawing.
 */

static void
draw_badge(cairo_t *cr, double cx, double cy, bool add, bool hot, bool down)
{
	double r = down ? 15 : 16;
	disc(cr, cx, cy, r + 1.5, 0x0B1211, 0.55);
	disc(cr, cx, cy, r, hot || down ? (add ? UI_ACCENT : UI_DANGER) : UI_TILE_HOT, 1);
	ui_icon(cr, add ? "plus" : "minus", cx, cy, 18, UI_TEXT, 1);
	if (hot || down) {
		ui_ring(cr, cx - r - UI_RING_W, cy - r - UI_RING_W, 2 * (r + UI_RING_W), 2 * (r + UI_RING_W), r + UI_RING_W);
	}
}

// x, y: the corner of the cell where it is now; rest: where its button is.
static void
draw_cell(cairo_t *cr, const struct app *a, const char *region, const struct panel *p, double x, double y, double alpha)
{
	bool still = !moving(), hot = still && ui_hot(p, region), down = still && ui_down(p, region);
	double cx = x + CELL_W / 2, cy = y + ICON_Y;
	double shine = edit && a->hidden ? alpha * 0.4 : alpha;
	if (shine < 1) {
		cairo_save(cr);
		cairo_rectangle(cr, x, y - 8, CELL_W, CELL_H);
		cairo_clip(cr);
		cairo_push_group(cr);
	}
	app_draw(cr, a, cx, cy, edit ? 80 : ICON_D, hot && !edit, down && !edit);
	if (shine < 1) {
		cairo_pop_group_to_source(cr);
		cairo_paint_with_alpha(cr, shine);
		cairo_restore(cr);
	}
	float_text(cr, says_opening(a) ? T("Opening…", "正在打开…") : a->name, cx, y + NAME_Y, CELL_W, name_style, shine);
	if (edit && still) {
		draw_badge(cr, cx + 31, cy - 29, a->hidden, hot, down);
	}
}

static void
draw_page(struct panel *p, cairo_t *cr, struct app **all, int n, int which)
{
	double x0, y0, x1, y1;
	cairo_clip_extents(cr, &x0, &y0, &x1, &y1);
	for (int i = 0; i < PER_PAGE && which * PER_PAGE + i < n; i++) {
		const struct app *a = all[which * PER_PAGE + i];
		double rest = GRID_X + (i % COLS) * STEP_X, y = GRID_Y + (i / COLS) * STEP_Y;
		double x = rest + (which - pos) * PAGE_W, middle = GRID_X + 2 * STEP_X;
		char region[32];
		app_region(region, !edit ? "app:" : a->hidden ? "add:" : "remove:", a->id);
		if (which == page && edit) {
			ui_region(p, region, UI_BUTTON, rest + 56, y - 10, 72, 56);
			ui_tip(p, region, a->hidden ? T("Put back", "放回主页") : T("Remove from Home", "从主页移除"));
		} else if (which == page) {
			ui_region(p, region, UI_BUTTON, rest, y, CELL_W, CELL_H);
			if (!moving() && ui_text_width(a->name, name_style) > CELL_W) {
				ui_tip(p, region, a->name); // it is cut below the icon
			}
		}
		double out = (fabs(x - middle) - 2 * STEP_X) / FADE, alpha = out <= 0 ? 1 : 1 - out;
		if (alpha > 0 && x - 16 < x1 && x + CELL_W + 16 > x0 && y - 16 < y1 && y + CELL_H + 16 > y0) {
			draw_cell(cr, a, region, p, x, y, alpha);
		}
	}
}

static void
draw_dots(cairo_t *cr, int n)
{
	int on = (int)lround(pos);
	for (int i = 0; i < n; i++) {
		double x = W / 2 + (i - (n - 1) / 2.0) * 22;
		ui_shade(cr, x, DOTS_Y, 12);
		disc(cr, x, DOTS_Y, i == on ? 5 : 3.5, UI_TEXT, i == on ? 1 : 0.6);
	}
}

static double
side(void)
{
	return fmax(SIDE, ceil(status_day_width() / 2) + 8 + 24);
}

static void
draw_top(struct panel *p, cairo_t *cr)
{
	double out = top_side = side();
	if (edit) {
		ui_text_button(p, cr, "done", T("Done", "完成"), W / 2 - 80, TOP - 28, 160, 56, UI_ON);
		return;
	}
	ui_round_button(p, cr, "tasks", "windows", W / 2 - out, TOP, 48, 56, 56, 0);
	ui_tip(p, "tasks", T("Tasks", "任务中心"));
	status_day(p, cr, W / 2, TOP, 2 * (out - 28)); // up to where they can be hit
	ui_round_button(p, cr, "notes", "bell", W / 2 + out, TOP, 48, 56, 56, 0);
	ui_tip(p, "notes", T("Notifications", "通知中心"));
	if (notes_unread() > 0) {
		disc(cr, W / 2 + out + 17, TOP - 17, 7, 0x0B1211, 0.8);
		disc(cr, W / 2 + out + 17, TOP - 17, 5, UI_DANGER, 1);
	}
}

static void
draw_empty(struct panel *p, cairo_t *cr)
{
	bool some = false; // that were taken off
	for (int i = 0; i < napps; i++) {
		some = some || (apps[i].hidden && !list_has(settings.hide, apps[i].id));
	}
	struct ui_text big = {.size = 20, .weight = 600, .align = UI_CENTER}, small = {.size = 15, .weight = 500, .align = UI_CENTER, .lines = 2};
	float_text(cr, some ? T("All applications are hidden", "应用都隐藏了") : T("No applications", "没有应用"), W / 2, 400, 600, big, 1);
	if (some) {
		ui_text_button(p, cr, "edit", T("Show hidden", "显示隐藏的应用"), W / 2 - 100, 440, 200, 56, 0);
	} else {
		float_text(cr, T("Applications that are installed appear here.", "装好的应用会出现在这里"), W / 2, 440, 600, small, 1);
	}
}

static void
draw(struct panel *p, cairo_t *cr)
{
	struct app *all[MAX_APPS];
	int n = items(all), count = pages();
	page = page >= count ? count - 1 : page;
	pos = moving() ? pos : page;
	ui_region(p, "grid", UI_SCROLL, 0, GRID_Y - 10, W, DOTS_Y + 20 - (GRID_Y - 10));
	draw_top(p, cr);
	for (int i = (int)floor(pos); i <= (int)ceil(pos); i++) {
		if (i >= 0 && i < count) {
			draw_page(p, cr, all, n, i);
		}
	}
	// A page that is only just pulled away from still has its buttons, also when it is not drawn.
	if (page < (int)floor(pos) || page > (int)ceil(pos)) {
		draw_page(p, cr, all, n, page);
	}
	if (n == 0) {
		draw_empty(p, cr);
	}
	draw_dots(cr, count);
	if (page > 0) {
		ui_round_button(p, cr, "prev", "chevron-left", 84, 440, 56, 72, 96, 0);
		ui_tip(p, "prev", T("Previous page", "上一页"));
	}
	if (page < count - 1) {
		ui_round_button(p, cr, "next", "chevron-right", W - 84, 440, 56, 72, 96, 0);
		ui_tip(p, "next", T("Next page", "下一页"));
	}
	ui_close_button(p, cr, W / 2, CLOSE_Y, 64);
}

/*
 * What the user does.
 */

static void
set_edit(bool on)
{
	if (edit != on) {
		edit = on;
		stop_moving();
		panel_redraw(&library);
	}
}

static void
click(struct panel *p, const char *region, double x, double y)
{
	(void)x;
	(void)y;
	struct app *a;
	if (!strcmp(region, "tasks")) {
		shell_open("tasks", p->id);
	} else if (!strcmp(region, "status")) {
		shell_open("control", p->id);
	} else if (!strcmp(region, "notes")) {
		notes_open(p->id);
	} else if (!strcmp(region, "close")) {
		panel_hide(p);
	} else if (!strcmp(region, "prev") || !strcmp(region, "next")) {
		settle(page + (region[0] == 'n' ? 1 : -1));
	} else if (!strcmp(region, "edit") || !strcmp(region, "done")) {
		set_edit(region[0] == 'e');
	} else if (moving()) {
		return; // the icons are not where they were
	} else if ((a = app_of_region(region, "app:"))) {
		lessons_opens(a);
		app_open(a, p->id);
	} else if ((a = app_of_region(region, "remove:"))) {
		app_hide(a, true);
	} else if ((a = app_of_region(region, "add:"))) {
		app_hide(a, false);
	}
}

static void
hold(struct panel *p, const char *region, double x, double y)
{
	if (strncmp(region, "app:", 4) != 0) {
		click(p, region, x, y); // a pinch that took a little longer
	} else if (!moving()) {
		set_edit(true);
	}
}

// The three dots on the icons of those that are awaited, as long as there are any.
static void
dots(void *data)
{
	(void)data;
	double next = OPENING_STEP;
	dots_timer = 0;
	look_who_comes();
	for (int i = 0; i < ncoming; i++) {
		const struct app *a = app_find(coming[i].app);
		double left = says_so_in(i);
		if (left > 0) {
			next = fmin(next, left);
		} else if (a && a->starting && library.on) {
			char region[32];
			app_region(region, "app:", a->id);
			panel_redraw_region(&library, region);
		}
	}
	if (ncoming > 0) {
		dots_timer = ui_timer(next, dots, NULL);
	}
}

static void
shown(struct panel *p, bool on, const char *why)
{
	if (on) {
		if (pulled) { // psl-spaced has ended meanwhile, and nobody says how the pull has
			stop_moving();
			panel_redraw(p);
		}
		ui_timer_stop(&dots_timer);
		dots(NULL);
		if (!strcmp(why, "home")) {
			lessons_home();
		}
	} else if (strcmp(why, "room") != 0) { // after a look at the room everything is as it was (8.3)
		by_itself = false;
		stop_moving();
		set_edit(false);
	}
}

/*
 * The part.
 */

static bool decided; // whether it opens by itself: once, when the desktop is in view for the first time
static int decide_timer;

static void
first_look(void *data)
{
	(void)data;
	decide_timer = 0;
	if (shell_mode != MODE_OPEN) {
		return; // when it is open again
	}
	decided = true;
	if (win_count() == 0 && !app_opening(NULL) && !lessons_on() && !shell_busy()) {
		panel_show(&library, NULL);
		by_itself = true;
	}
}

static void
changed(unsigned what)
{
	if (!decided && !decide_timer && ui_connected() && shell_mode == MODE_OPEN) {
		decide_timer = ui_timer(DECIDE, first_look, NULL); // psl-spaced sends its windows in a moment
	}
	if (by_itself && win_count() > 0) { // one has come up before it: that is not to be covered
		by_itself = false;
		panel_hide(&library);
	}
	if (what & CH_APPS) {
		panel_redraw(&library);
		ui_timer_stop(&dots_timer);
		dots(NULL);
	}
	if ((what & CH_STATUS) && side() != top_side) {
		panel_redraw(&library); // the buttons beside the line give way to a longer date
	} else if (what & CH_STATUS) {
		panel_redraw_region(&library, "status");
	}
	if (what & CH_NOTES) {
		panel_redraw_region(&library, "notes");
	}
}

static void
start(void)
{
	panel_add(&library);
}

static void
shots(const char *dir)
{
	ui_shot(&library, dir, "", NULL, NULL);
	ui_shot(&library, dir, "-hot", "app:files", NULL);
	ui_shot(&library, dir, "-down", "app:files", "app:files");
	ui_shot(&library, dir, "-next", "next", NULL);
	pulled = true;
	pos = 0.35;
	ui_shot(&library, dir, "-pulled", NULL, NULL);
	stop_moving();
	page = 1;
	ui_shot(&library, dir, "-2", "prev", NULL);
	page = 0;
	struct app *mail = app_find("mail"), *maps = app_find("maps");
	mail->starting = true;
	ui_shot(&library, dir, "-starting", NULL, NULL);
	mail->starting = false;
	edit = true;
	maps->hidden = true;
	ui_shot(&library, dir, "-edit", "remove:files", NULL);
	page = 1;
	ui_shot(&library, dir, "-edit-2", "add:maps", NULL);
	edit = maps->hidden = false;
	page = 0;
	int n = napps;
	napps = 0;
	ui_shot(&library, dir, "-empty", NULL, NULL);
	napps = 1;
	apps[0].hidden = true;
	ui_shot(&library, dir, "-hidden", NULL, NULL);
	apps[0].hidden = false;
	napps = n;
}

const struct part part_library = {.name = "library", .start = start, .changed = changed, .shots = shots};
