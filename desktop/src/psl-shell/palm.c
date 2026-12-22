// SPDX-License-Identifier: BSL-1.0
/*
 * palm.c - the home button beside the raised hand, with the time and the battery above it
 * (05-shell.md 5.4 and 9.7). psl-spaced decides when it is there and what a pinch does. It is there only
 * while it is looked at, so it is always drawn that way; it is seen in front of a hand and has no
 * ground, so it brings its own contrast.
 */
#define _GNU_SOURCE
#include "shell.h"

#include <math.h>
#include <stdio.h>

#define W 96.0
#define H 72.0
#define PILL_W 44.0
#define PILL_H 36.0
#define PILL_CY 46.0
#define LINE_H 18.0
#define BATTERY_W 15.0
#define BATTERY_H 8.0
#define BOLT_W 9.0
#define LOW 15 // percent; red from here on

static void
draw_battery(cairo_t *cr, double x, double cy, uint32_t rgb)
{
	double body = BATTERY_W - 2, level = fmin(fmax(status.battery / 100.0, 0.2), 1); // less could not be seen
	ui_round(cr, x + 0.5, cy - BATTERY_H / 2 + 0.5, body - 1, BATTERY_H - 1, 2);
	ui_color(cr, rgb, 1);
	cairo_set_line_width(cr, 1);
	cairo_stroke(cr);
	ui_box(cr, x + body + 0.5, cy - 1.5, 1.5, 3, 0.5, rgb, 1);
	ui_box(cr, x + 1.5, cy - BATTERY_H / 2 + 1.5, (body - 3) * level, BATTERY_H - 3, 1, rgb, 1);
}

// Time, battery or bolt, percent. "10:24 100%" just fits.
static void
draw_line(cairo_t *cr)
{
	char clock[16], percent[16] = "";
	struct ui_text st = {.size = 11, .weight = 600};
	strftime(clock, sizeof(clock), "%H:%M", &status.now);
	double tw = ceil(ui_text_width(clock, st)) + 1, sign = status.charging ? BOLT_W : BATTERY_W, pw = 0, w = tw;
	if (status.has_battery) {
		snprintf(percent, sizeof(percent), "%d%%", status.battery);
		pw = ceil(ui_text_width(percent, st)) + 1;
		w += 4 + sign + 2 + pw;
	}
	double x = (W - w) / 2, cy = LINE_H / 2;
	ui_box(cr, x - 6, 0, w + 12, LINE_H, LINE_H / 2, UI_PLATE, UI_PLATE_A);
	ui_text_mid(cr, clock, x, cy, tw, st);
	if (!status.has_battery) {
		return;
	}
	st.rgb = status.battery <= LOW && !status.charging ? 0xFF8A7E : UI_TEXT;
	x += tw + 4;
	if (status.charging) {
		ui_icon(cr, "charge", x + sign / 2, cy, 13, st.rgb, 1);
	} else {
		draw_battery(cr, x, cy, st.rgb);
	}
	ui_text_mid(cr, percent, x + sign + 2, cy, pw, st);
}

static void
draw(struct panel *p, cairo_t *cr)
{
	bool down = p->down[0];
	double x = -PILL_W / 2, y = -PILL_H / 2;
	ui_region(p, "home", UI_BUTTON, W / 2 - 28, PILL_CY - 24, 56, 48);
	draw_line(cr);
	cairo_save(cr);
	cairo_translate(cr, W / 2, PILL_CY);
	cairo_scale(cr, down ? 0.86 : 1, down ? 0.86 : 1);
	ui_box(cr, x, y, PILL_W, PILL_H, PILL_H / 2, down ? UI_ACCENT : UI_TILE_HOT, 1);
	ui_icon(cr, "home", 0, 0, 22, UI_TEXT, 1);
	ui_ring(cr, x, y, PILL_W, PILL_H, PILL_H / 2);
	cairo_restore(cr);
}

static struct panel palm = {.id = "palm", .kind = "palm", .w = W, .h = H, .detail = 3, .draw = draw};

static void
start(void)
{
	panel_add(&palm);
}

static void
changed(unsigned what)
{
	if (what & CH_STATUS) {
		panel_redraw(&palm);
	}
}

static void
shots(const char *dir)
{
	struct status was = status;
	ui_shot(&palm, dir, "", NULL, NULL);
	ui_shot(&palm, dir, "-down", NULL, "home");
	status.battery = 9;
	ui_shot(&palm, dir, "-low", NULL, NULL);
	status.battery = 100;
	ui_shot(&palm, dir, "-full", NULL, NULL);
	status.charging = true;
	ui_shot(&palm, dir, "-charging", NULL, NULL);
	status.has_battery = false;
	ui_shot(&palm, dir, "-no-battery", NULL, NULL);
	status = was;
}

const struct part part_palm = {.name = "palm", .start = start, .changed = changed, .shots = shots};
