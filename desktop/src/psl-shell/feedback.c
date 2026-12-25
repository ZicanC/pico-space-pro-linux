// SPDX-License-Identifier: BSL-1.0
/*
 * feedback.c - what shows up for a moment: a message, the volume, the immersion (05-shell.md 3.7 and
 * 9.7); and what psl-spaced places: a drop at the corner of a window that is looked at (3.3), and a dot
 * where a controller or the head points (4.1).
 */
#define _GNU_SOURCE
#include "shell.h"

#include "../shell-proto/shell_proto.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

/*
 * A panel that goes away by itself. In between it is not kept at psl-spaced, where every panel takes room.
 */

#define SHOW_S 3.0

struct moment
{
	struct panel p; // data: the moment
	int timer;
};

static void
moment_over(void *data)
{
	struct moment *m = data;
	bool in_use = m->p.hot[0] || m->p.down[0];
	m->timer = in_use ? ui_timer(1, moment_over, m) : 0;
	if (!in_use) {
		panel_drop(&m->p);
	}
}

static void
moment_wait(struct moment *m)
{
	ui_timer_stop(&m->timer);
	m->timer = ui_timer(SHOW_S, moment_over, m);
}

static void
moment_show(struct moment *m, double w, double h)
{
	panel_size(&m->p, w, h);
	panel_add(&m->p);
	panel_redraw(&m->p);
	panel_show(&m->p, NULL);
	moment_wait(m);
}

static void
moment_shown(struct panel *p, bool on, const char *why)
{
	(void)why;
	if (on) {
		moment_wait(p->data); // it is only now in view
	}
}

/*
 * Messages.
 */

#define TOAST_W 320.0 // at most
#define PAD 18.0
#define ICON 22.0
#define ICON_GAP 12.0

static char toast_text[200], toast_picture[32];
static uint32_t toast_rgb; // of the picture

static struct ui_text
toast_style(int lines)
{
	return (struct ui_text){.size = 16, .weight = 500, .align = toast_picture[0] ? UI_LEFT : UI_CENTER, .lines = lines};
}

static void
toast_draw(struct panel *p, cairo_t *cr)
{
	double x = PAD;
	ui_plate(cr, 0, 0, p->w, p->h, 24);
	if (toast_picture[0]) {
		ui_icon(cr, toast_picture, x + ICON / 2, p->h / 2, ICON, toast_rgb, 1);
		x += ICON + ICON_GAP;
	}
	ui_text_mid(cr, toast_text, x, p->h / 2, p->w - PAD - x, toast_style(2));
}

static struct moment message = {
    .p = {.id = "toast", .kind = "toast", .draw = toast_draw, .shown = moment_shown, .data = &message}};

void (*toast_instead)(const char *text);

static void
toast_show(const char *icon, uint32_t rgb, const char *text, bool always)
{
	if (message.p.always != always) {
		panel_drop(&message.p); // what stands there now is not to be seen in the place of the other, not even for a moment
		message.p.always = always;
	}
	copy_str(toast_picture, sizeof(toast_picture), icon ? icon : "");
	toast_rgb = rgb;
	copy_str(toast_text, sizeof(toast_text), text);
	for (char *c = toast_text; *c; c++) {
		*c = (unsigned char)*c < 0x20 ? ' ' : *c;
	}
	double around = 2 * PAD + (toast_picture[0] ? ICON + ICON_GAP : 0);
	double w = fmin(ceil(ui_text_width(toast_text, toast_style(1))) + 1, TOAST_W - around);
	double h = ui_text_height(toast_text, w, toast_style(2));
	// Two lines should be about as long as each other: the narrowest column that still takes only two.
	for (double least = w / 2; h > 30 && w - least > 2;) {
		double mid = (w + least) / 2;
		if (ui_text_height(toast_text, mid, toast_style(3)) > h + 1) {
			least = mid;
		} else {
			w = mid;
		}
	}
	moment_show(&message, ceil(w) + around, fmax(ceil(h) + 26, 46));
}

void
toast_sign(const char *icon, uint32_t rgb, const char *text)
{
	if (toast_instead) {
		toast_instead(text);
	} else if (shell_mode != MODE_SHUT) { // it may be the name of a file
		toast_show(icon, rgb, text, false);
	}
}

void
toast_icon(const char *icon, const char *text)
{
	toast_sign(icon, UI_TEXT, text);
}

void
toast_always(const char *icon, const char *text)
{
	toast_show(icon, UI_TEXT, text, true);
}

void
toast(const char *text)
{
	toast_icon(NULL, text);
}

// 6.7: the user has walked away while the room cannot be seen well. Said once, until psl-spaced says that it is over.
static void
safety(const struct sm_msg *m)
{
	static bool away;
	if (!strcmp(m->verb, "safety") || !strcmp(m->verb, "hello")) {
		bool was = away;
		away = sm_int_or(m, "on", 0) != 0;
		if (away && !was) {
			toast_always("walk", T("You have moved away, check your surroundings", "走远了，看一下周围"));
		}
	}
}

/*
 * Volume: a slider that can also be used.
 */

#define VOLUME_W 242.0
#define VOLUME_H 56.0

static void
volume_draw(struct panel *p, cairo_t *cr)
{
	const char *icon = status.muted || status.volume <= 0 ? "volume-off" : status.volume < 0.5 ? "volume-low" : "volume";
	ui_slider(p, cr, "volume", icon, status.volume, 0, 0, VOLUME_W, VOLUME_H, 0);
	if (!p->hot[0] && !p->down[0]) { // it has no plate; without the ring it needs an edge
		ui_round(cr, 0.5, 0.5, VOLUME_W - 1, VOLUME_H - 1, VOLUME_H / 2);
		ui_color(cr, 0xFFFFFF, 0.14);
		cairo_set_line_width(cr, 1);
		cairo_stroke(cr);
	}
}

static void
volume_click(struct panel *p, const char *region, double x, double y)
{
	(void)region;
	(void)y;
	status_set_volume(ui_slider_at(x, 0, VOLUME_W, VOLUME_H));
	moment_wait(p->data);
}

// Like the slider in the control centre: the value follows the hand from where it is.
static void
volume_drag(struct panel *p, const char *region, enum ui_phase phase, double x, double y, double dx, double dy)
{
	(void)region;
	(void)x;
	(void)y;
	(void)dy;
	static double from;
	const double range = VOLUME_W - VOLUME_H; // of the knob
	if (phase == UI_BEGIN) {
		from = status.volume - dx / range;
	}
	status_set_volume(from + dx / range);
	moment_wait(p->data);
}

static struct moment volume = {.p = {.id = "volume",
                                     .kind = "volume",
                                     .draw = volume_draw,
                                     .click = volume_click,
                                     .hold = volume_click,
                                     .drag = volume_drag,
                                     .shown = moment_shown,
                                     .data = &volume}};

void
feedback_volume(void)
{
	const struct panel *control = panel_find("control");
	if (!status.has_volume) {
		toast_icon("volume-off", T("There is no sound device", "没有声音设备"));
	} else if (!control || !control->on) { // it has a slider for the volume itself
		moment_show(&volume, VOLUME_W, VOLUME_H);
	}
}

/*
 * Immersion: a scale in a half circle, from the room on the left to nothing of it on the right.
 */

#define DOME_W 168.0
#define DOME_H 96.0
#define DOME_R 84.0
#define SCALE_R 62.0
#define SCALE_W 14.0

static double immersion;

static void
immersion_draw(struct panel *p, cairo_t *cr)
{
	(void)p;
	double cx = DOME_R, cy = DOME_R, foot = DOME_H - DOME_R;
	for (int edge = 0; edge < 2; edge++) {
		double in = edge * 0.5;
		cairo_new_path(cr);
		cairo_arc(cr, cx, cy, DOME_R - in, M_PI, 2 * M_PI);
		cairo_arc(cr, DOME_W - foot, cy, foot - in, 0, M_PI / 2);
		cairo_arc(cr, foot, cy, foot - in, M_PI / 2, M_PI);
		cairo_close_path(cr);
		if (edge) {
			ui_color(cr, 0xFFFFFF, 0.14);
			cairo_set_line_width(cr, 1);
			cairo_stroke(cr);
		} else {
			ui_color(cr, UI_PLATE, UI_PLATE_A);
			cairo_fill(cr);
		}
	}
	double end = M_PI * (1 + immersion);
	cairo_set_line_cap(cr, CAIRO_LINE_CAP_ROUND);
	cairo_set_line_width(cr, SCALE_W);
	cairo_arc(cr, cx, cy, SCALE_R, M_PI, 2 * M_PI);
	ui_color(cr, UI_TILE, 1);
	cairo_stroke(cr);
	cairo_arc(cr, cx, cy, SCALE_R, M_PI, end);
	ui_color(cr, UI_ACCENT, 1);
	cairo_stroke(cr);
	cairo_arc(cr, cx + SCALE_R * cos(end), cy + SCALE_R * sin(end), SCALE_W / 2, 0, 2 * M_PI);
	ui_color(cr, UI_TEXT, 1);
	cairo_fill(cr);
	char text[16];
	snprintf(text, sizeof(text), "%.0f%%", immersion * 100);
	ui_text_mid(cr, text, 30, 58, DOME_W - 60, (struct ui_text){.size = 24, .weight = 700, .align = UI_CENTER});
	ui_text_mid(cr, T("Immersion", "沉浸度"), 36, 80, DOME_W - 72, (struct ui_text){.size = 12, .weight = 500, .rgb = UI_TEXT2, .align = UI_CENTER});
}

static struct moment dome = {
    .p = {.id = "immersion", .kind = "immersion", .draw = immersion_draw, .shown = moment_shown, .data = &dome}};

void
feedback_immersion(double value)
{
	immersion = fmin(fmax(value, 0), 1);
	moment_show(&dome, DOME_W, DOME_H);
}

/*
 * The drop and the dot. psl-spaced decides when they are visible.
 */

// It is drawn for the lower right corner: the tip points at it, up to the left. psl-spaced turns it for the other three, so
// nothing in it may have a direction of its own, as a shadow would. The dark edge is for what is white behind it.
static void
corner_draw(struct panel *p, cairo_t *cr)
{
	const double tip = 4, mid = 20, r = 12;
	const double to_tip = 1.25 * M_PI, side = acos(r / hypot(mid - tip, mid - tip)); // where the straight sides meet the round end
	ui_region(p, "dot", UI_AREA, 0, 0, p->w, p->h); // so that psl-spaced can say that it is held
	bool down = p->down[0];
	cairo_push_group(cr);
	cairo_translate(cr, mid, mid);
	cairo_scale(cr, down ? 1 / 1.1 : 1, down ? 1 / 1.1 : 1);
	cairo_new_path(cr);
	cairo_move_to(cr, tip - mid, tip - mid);
	cairo_arc(cr, 0, 0, r, to_tip + side, to_tip - side + 2 * M_PI);
	cairo_close_path(cr);
	cairo_set_line_join(cr, CAIRO_LINE_JOIN_ROUND);
	cairo_set_line_width(cr, 2.5); // half of it is outside
	ui_color(cr, UI_PLATE, 0.55);
	cairo_stroke_preserve(cr);
	ui_color(cr, UI_TEXT, 1);
	cairo_fill(cr);
	cairo_pop_group_to_source(cr);
	cairo_paint_with_alpha(cr, down ? 0.6 : 1);
}

// Whatever is behind it, one of the three stands out: dark outline, light edge, dark middle.
static void
cursor_draw(struct panel *p, cairo_t *cr)
{
	(void)p;
	const struct
	{
		double d, alpha;
		uint32_t rgb;
	} discs[] = {{16, UI_DISC_A, UI_PLATE}, {14, 1, UI_TEXT}, {9, 1, UI_PLATE}};
	for (int i = 0; i < 3; i++) {
		ui_box(cr, 8 - discs[i].d / 2, 8 - discs[i].d / 2, discs[i].d, discs[i].d, discs[i].d / 2, discs[i].rgb, discs[i].alpha);
	}
}

static struct panel corner = {.id = "corner", .kind = "corner", .w = 40, .h = 40, .draw = corner_draw};
static struct panel cursor = {.id = "cursor", .kind = "cursor", .w = 16, .h = 16, .draw = cursor_draw};

static void
start(void)
{
	panel_add(&corner);
	panel_add(&cursor);
}

static void
changed(unsigned what)
{
	if (what & CH_STATUS) {
		panel_redraw(&volume.p);
	}
}

/*
 * Pictures.
 */

static void
volume_shot(const char *dir, const char *suffix, const char *hot, double value, bool muted)
{
	status.volume = value;
	status.muted = muted;
	feedback_volume();
	ui_shot(&volume.p, dir, suffix, hot, NULL);
}

static void
immersion_shot(const char *dir, const char *suffix, double value)
{
	feedback_immersion(value);
	ui_shot(&dome.p, dir, suffix, NULL, NULL);
}

static void
toast_shot(const char *dir, const char *suffix, const char *icon, const char *text)
{
	toast_icon(icon, text);
	ui_shot(&message.p, dir, suffix, NULL, NULL);
}

static void
shots(const char *dir)
{
	struct status was = status;
	toast_shot(dir, "", NULL, T("Text Editor did not open", "“文本编辑器”没能打开"));
	toast_shot(dir, "-short", NULL, T("Saved", "好"));
	toast_shot(dir, "-icon", "eye", T("Pointing with the eyes", "用眼睛指向"));
	toast_shot(dir, "-safety", "walk", T("You have moved away, check your surroundings", "走远了，看一下周围"));
	toast_shot(dir, "-two", "warning", T("You are not allowed to shut down this device", "当前用户没有关机的权限，请用管理员账户登录以后再试一次"));
	toast_shot(dir, "-plain-two", NULL, T("The picture of the window is in the folder Pictures", "窗口的图片放在“图片”文件夹里，名字是当时的日期和时间"));
	toast_shot(dir, "-long", "info", T("A message that does not fit into two lines ends with an ellipsis, there is no room for more than this",
	                                   "两行放不下的文字以省略号结束，这里没有更多的地方可以写了，再多的字也看不见，所以要写得短一点"));
	volume_shot(dir, "", NULL, 0.4, false);
	volume_shot(dir, "-hot", "volume", 0.7, false);
	volume_shot(dir, "-full", NULL, 1, false);
	volume_shot(dir, "-zero", NULL, 0, false);
	volume_shot(dir, "-muted", NULL, 0.4, true);
	status = was;
	immersion_shot(dir, "", 0.4);
	immersion_shot(dir, "-none", 0);
	immersion_shot(dir, "-full", 1);
	ui_shot(&corner, dir, "", NULL, NULL);
	ui_shot(&corner, dir, "-down", NULL, "dot");
	ui_shot(&cursor, dir, "", NULL, NULL);
}

const struct part part_feedback = {.name = "feedback", .start = start, .changed = changed, .message = safety, .shots = shots};
