// SPDX-License-Identifier: BSL-1.0
/*
 * control.c - the control centre: time and network, sound, brightness and immersion, the scenery, pictures, and the
 * settings that are changed often. 05-shell.md 9.3.
 */
#define _GNU_SOURCE
#include "shell.h"

#include "../psl-spaced/environment.h"
#include "../shell-proto/shell_proto.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

#define PANEL_W 740.0
#define PANEL_H 592.0
#define PLATE_X 40.0
#define PLATE_H 420.0
#define HEAD_Y 56.0 // middle of the line with the time
#define ROW_H 56.0
#define TILE_W 128.0
#define SLIDER_X 360.0
#define SLIDER_W 164.0
#define ROUND 56.0 // the round buttons on the right; two of them share a column
#define ROUND_HIT 60.0
static const double tile_x[] = {72, 216}, round_x[] = {568, 640}, row_y[] = {116, 188, 260, 332};
static const double head_x[] = {496, 568, 640}; // the buttons beside the time

static struct panel control;
static bool room; // the room is being looked at

/*
 * Settings with a few values: every click goes to the next one.
 */

struct value
{
	const char *key, *en, *zh, *icon;
};
static const struct cycle
{
	const char *region, *en, *zh;
	int row, side;
	char *field;
	size_t size;
	int n;
	struct value values[3];
} cycles[] = {
    {"pointing", "Point with", "指向方式", 1, 0, settings.pointing, sizeof(settings.pointing), 2,
     {{"eyes", "eyes", "眼睛", "eye"}, {"head", "head", "头", "head"}}},
    {"window_size", "Window size", "窗口大小", 1, 1, settings.window_size, sizeof(settings.window_size), 3,
     {{"large", "large", "大", "size"}, {"medium", "medium", "中", "size"}, {"small", "small", "小", "size"}}},
    {"pinch", "Pinch", "捏合力度", 2, 0, settings.pinch, sizeof(settings.pinch), 3,
     {{"light", "light", "轻", "pinch"}, {"standard", "standard", "标准", "pinch"}, {"firm", "firm", "用力", "pinch"}}},
    {"language", "Language", "语言", 2, 1, settings.language, sizeof(settings.language), 3,
     {{"auto", "automatic", "跟随系统", "globe"}, {"zh", "Chinese", "中文", "globe"}, {"en", "English", "英文", "globe"}}},
};
#define NCYCLES (sizeof(cycles) / sizeof(cycles[0]))

static int
cycle_at(const struct cycle *c)
{
	for (int i = 0; i < c->n; i++) {
		if (!strcmp(c->field, c->values[i].key)) {
			return i;
		}
	}
	return 0;
}

static void
cycle_next(const struct cycle *c)
{
	copy_str(c->field, c->size, c->values[(cycle_at(c) + 1) % c->n].key);
	settings_changed();
	if (!strcmp(settings.language, "zh") && c->field == settings.language && !ui_chinese()) {
		toast_icon("globe", "There is no Chinese font, the texts stay English");
	}
}

/*
 * Sliders. While one is held its own value counts: what the system answers comes later and would pull it back.
 */

#define SEND_EVERY (1.0 / 30) // seconds

struct slider
{
	const char *region;
	int row;
	bool held, refused;   // refused: this drag has been answered with a reason
	double value;         // while it is held
	double value0, dx0;   // where the drag began
	double sent, sent_at; // the last value that was passed on
	int timer;            // passes on the present value
	double (*get)(void);
	void (*set)(double v);
	const char *(*missing)(void); // why it does not work, or NULL
};

static double
volume_get(void)
{
	return status.muted ? 0 : status.volume;
}

static const char *
volume_missing(void)
{
	return status.has_volume ? NULL : T("There is no sound device", "没有声音设备");
}

static double
light_get(void)
{
	return status.light;
}

static const char *
light_missing(void)
{
	return status.has_light ? NULL : T("The brightness of this display cannot be changed", "这块屏幕的亮度不能调");
}

static double
immersion_get(void)
{
	return settings.immersion;
}

static void
immersion_set(double v)
{
	struct sm_out *m = ui_msg("immersion");
	sm_num(m, "value", v);
	ui_send(m);
	settings_immersion(v, false); // saved when psl-spaced says that it has come to rest
}

static const char *
immersion_missing(void)
{
	return NULL;
}

static struct slider sliders[] = {
    {.region = "volume", .row = 0, .get = volume_get, .set = status_set_volume, .missing = volume_missing},
    {.region = "light", .row = 1, .get = light_get, .set = status_set_light, .missing = light_missing},
    {.region = "immersion", .row = 2, .get = immersion_get, .set = immersion_set, .missing = immersion_missing},
};
#define NSLIDERS (sizeof(sliders) / sizeof(sliders[0]))

static struct slider *
slider_find(const char *region)
{
	for (size_t i = 0; i < NSLIDERS; i++) {
		if (!strcmp(sliders[i].region, region)) {
			return &sliders[i];
		}
	}
	return NULL;
}

static double
slider_value(const struct slider *s)
{
	return s->held ? s->value : s->get();
}

static void
slider_send(void *data)
{
	struct slider *s = data;
	s->timer = 0;
	if (s->value != s->sent) {
		s->sent = s->value;
		s->sent_at = ui_now();
		s->set(s->value);
	}
}

static void
slider_move(struct slider *s, double value, bool last)
{
	s->value = fmin(fmax(value, 0), 1);
	double wait = s->sent_at + SEND_EVERY - ui_now();
	if (last || wait <= 0) {
		ui_timer_stop(&s->timer);
		slider_send(s);
	} else if (!s->timer) {
		s->timer = ui_timer(wait, slider_send, s);
	}
	panel_redraw_region(&control, s->region);
}

static void
slider_click(struct slider *s, double x)
{
	if (s->missing()) {
		toast(s->missing());
		return;
	}
	s->sent = -1;
	slider_move(s, ui_slider_at(x, SLIDER_X, SLIDER_W, ROW_H), true);
}

// The value follows the hand from where it is: where exactly the slider was looked at does not matter.
static void
slider_drag(struct slider *s, enum ui_phase phase, double dx)
{
	if (phase == UI_BEGIN) {
		s->refused = s->missing() != NULL;
		if (s->refused) {
			toast(s->missing());
			return;
		}
		s->value = s->value0 = s->sent = s->get();
		s->dx0 = dx;
		s->held = true;
	}
	if (s->refused || !s->held) {
		return;
	}
	double range = SLIDER_W - ROW_H; // of the knob
	bool last = phase == UI_END || phase == UI_CANCEL;
	slider_move(s, s->value0 + (dx - s->dx0) / range, last);
	s->held = !last;
}

/*
 * Buttons.
 */

static void
tell(const char *what)
{
	struct sm_out *m = ui_msg("do");
	sm_str(m, "name", what);
	ui_send(m);
}

static void
on_wifi(void)
{
	if (status.has_wifi) {
		status_set_wifi(!status.wifi_on);
	} else {
		toast(status.has_network ? T("Connected by cable, there is no Wi-Fi device", "已用网线连接，没有 Wi-Fi 设备")
		                         : T("There is no Wi-Fi device", "没有 Wi-Fi 设备"));
	}
}

static void
on_notes(void)
{
	notes_open("control");
}

static void
on_settings(void)
{
	struct app *a = app_find("psl-settings");
	if (a) {
		app_open(a, "control");
	} else {
		toast(T("The settings are not installed", "没有装设置"));
	}
}

static void
on_recenter(void)
{
	tell("recenter");
}

static void
on_room(void)
{
	tell(room ? "room_off" : "room_on");
}

static void
on_dnd(void)
{
	settings.dnd = !settings.dnd;
	settings_changed();
}

static void
on_bluetooth(void)
{
	toast(T("Bluetooth is not supported yet", "还不支持蓝牙"));
}

static void
on_screenshot(void)
{
	picture_take(settings.picture, &control);
}

static void
on_environment(void)
{
	if (status_no_scenery()) {
		toast(status_no_scenery());
	} else {
		settings_environment(env_find(settings.environment) < 0 ? space_here()->last : "none");
	}
}

static void
on_keyboard(void)
{
	keyboard_toggle();
	if (keyboard_on()) {
		panel_hide(&control); // it covers the window that is to be typed into
	} else {
		panel_redraw_region(&control, "keyboard");
	}
}

static void
on_spaces(void)
{
	shell_open("spaces", "control");
}

static void
on_lock(void)
{
	if (lock_has_pin()) {
		lock_now();
	} else {
		lock_set("control");
	}
}

static void
on_eyes(void)
{
	if (setup_eyes_there()) {
		setup_eyes();
	} else {
		toast_icon("eye", T("There are no data from the eyes", "没有眼睛的数据"));
	}
}

static void
on_lessons(void)
{
	lessons_begin();
}

// The action "home" would only close this panel (05-shell.md 6.1).
static void
on_home(void)
{
	shell_open("library", "control");
}

static void
on_close(void)
{
	panel_hide(&control);
}

static void
on_power(void)
{
	panel_hide(&control); // it would stick out behind the slider
	power_open();
}

static const struct
{
	const char *region;
	void (*click)(void);
} buttons[] = {
    {"notes", on_notes},           {"settings", on_settings},   {"power", on_power},
    {"wifi", on_wifi},             {"recenter", on_recenter},   {"room", on_room},
    {"dnd", on_dnd},               {"bluetooth", on_bluetooth}, {"screenshot", on_screenshot},
    {"environment", on_environment}, {"keyboard", on_keyboard}, {"spaces", on_spaces},
    {"lock", on_lock},             {"eyes", on_eyes},           {"lessons", on_lessons},
    {"home", on_home},             {"close", on_close},
};

static void
click(struct panel *p, const char *region, double x, double y)
{
	(void)p;
	(void)y;
	struct slider *s = slider_find(region);
	if (s) {
		slider_click(s, x);
	}
	for (size_t i = 0; i < NCYCLES; i++) {
		if (!strcmp(cycles[i].region, region)) {
			cycle_next(&cycles[i]);
		}
	}
	for (size_t i = 0; i < sizeof(buttons) / sizeof(buttons[0]); i++) {
		if (!strcmp(buttons[i].region, region)) {
			buttons[i].click();
		}
	}
}

/*
 * Two of the buttons have a menu.
 */

static struct menu_item
choice(const char *id, const char *text, bool now)
{
	struct menu_item it = {.icon = now ? "check" : NULL};
	copy_str(it.id, sizeof(it.id), id);
	copy_str(it.text, sizeof(it.text), text);
	return it;
}

static void
on_picture(const char *id, void *data)
{
	(void)data;
	copy_str(settings.picture, sizeof(settings.picture), id);
	settings_changed();
	on_screenshot();
}

static void
on_scenery(const char *id, void *data)
{
	(void)data;
	settings_environment(id);
}

static void
hold(struct panel *p, const char *region, double x, double y)
{
	struct menu_item it[9];
	int n = 0, now = env_find(settings.environment);
	if (!strcmp(region, "screenshot")) {
		bool view = !strcmp(settings.picture, "view");
		it[n++] = choice("window", T("Current window", "当前窗口"), !view);
		it[0].faint = !win_focused();
		it[n++] = choice("view", T("Whole view", "整个视野"), view);
		menu_open(p->id, tile_x[1] + TILE_W / 2, row_y[1] + ROW_H + 4, false, it, n, on_picture, NULL);
	} else if (!strcmp(region, "environment") && !status_no_scenery()) {
		for (; n < env_count() && n < 8; n++) {
			it[n] = choice(env_info(n)->id, T(env_info(n)->en, env_info(n)->zh), n == now);
		}
		it[n++] = choice("none", T("Off", "关"), now < 0);
		menu_open(p->id, tile_x[0] + TILE_W / 2, row_y[2] + ROW_H + 4, false, it, n, on_scenery, NULL);
	} else {
		click(p, region, x, y); // a pinch that took a little longer
	}
}

static void
drag(struct panel *p, const char *region, enum ui_phase phase, double x, double y, double dx, double dy)
{
	(void)p;
	(void)x;
	(void)y;
	(void)dy;
	struct slider *s = slider_find(region);
	if (s) {
		slider_drag(s, phase, dx);
	}
}

/*
 * Drawing.
 */

static void
date_text(char *out, size_t size)
{
	static const char *const days[] = {"Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"};
	static const char *const days_zh[] = {"日", "一", "二", "三", "四", "五", "六"};
	static const char *const months[] = {"January", "February", "March",     "April",   "May",      "June",
	                                     "July",    "August",   "September", "October", "November", "December"};
	const struct tm *t = &status.now;
	if (ui_chinese()) {
		snprintf(out, size, "%d月%d日 星期%s", t->tm_mon + 1, t->tm_mday, days_zh[t->tm_wday % 7]);
	} else {
		snprintf(out, size, "%s, %d %s", days[t->tm_wday % 7], t->tm_mday, months[t->tm_mon % 12]);
	}
}

static void
draw_unread(cairo_t *cr, double cx, double cy)
{
	int n = notes_unread();
	if (!n) {
		return;
	}
	char text[8];
	snprintf(text, sizeof(text), n > 99 ? "99+" : "%d", n);
	struct ui_text st = {.size = 12, .weight = 700, .align = UI_CENTER};
	double w = fmax(ui_text_width(text, st) + 10, 20);
	ui_box(cr, cx - w / 2, cy - 10, w, 20, 10, UI_DANGER, 1);
	ui_text_mid(cr, text, cx - w / 2, cy, w, st);
}

static void
draw_head(struct panel *p, cairo_t *cr)
{
	char text[96];
	struct ui_text big = {.size = 44, .weight = 700}, date = {.size = 17, .weight = 600};
	struct ui_text small = {.size = 14, .weight = 400, .rgb = UI_TEXT2};
	snprintf(text, sizeof(text), "%02d:%02d", status.now.tm_hour, status.now.tm_min);
	double x = tile_x[0] + ui_text_width(text, big) + 20, w = head_x[0] - ROUND_HIT / 2 - 16 - x;
	ui_text_mid(cr, text, tile_x[0], HEAD_Y, x - tile_x[0], big);
	date_text(text, sizeof(text));
	ui_text_mid(cr, text, x, HEAD_Y - (status.has_battery ? 11 : 0), w, date);
	if (status.has_battery) {
		snprintf(text, sizeof(text), status.charging ? T("Battery %d%%, charging", "电量 %d%%，正在充电") : T("Battery %d%%", "电量 %d%%"),
		         status.battery);
		ui_text_mid(cr, text, x, HEAD_Y + 13, w, small);
	}
	ui_round_button(p, cr, "notes", "bell", head_x[0], HEAD_Y, 48, ROUND_HIT, ROW_H, 0);
	ui_tip(p, "notes", T("Notifications", "通知"));
	draw_unread(cr, head_x[0] + 16, HEAD_Y - 16);
	ui_round_button(p, cr, "settings", "settings", head_x[1], HEAD_Y, 48, ROUND_HIT, ROW_H, 0);
	ui_tip(p, "settings", T("Settings", "设置"));
	ui_round_button(p, cr, "power", "power", head_x[2], HEAD_Y, 48, ROUND_HIT, ROW_H, 0);
	ui_tip(p, "power", T("Shut down or restart", "关机或重启"));
}

static void
draw_tile(struct panel *p, cairo_t *cr, int column, int row, const char *region, const char *icon, const char *title, const char *sub,
          unsigned flags, const char *tip)
{
	ui_pill(p, cr, region, icon, title, sub, tile_x[column], row_y[row], TILE_W, ROW_H, flags);
	ui_tip(p, region, tip);
}

static void
draw_round(struct panel *p, cairo_t *cr, int side, int row, const char *region, const char *icon, unsigned flags, const char *tip)
{
	ui_round_button(p, cr, region, icon, round_x[side], row_y[row] + ROW_H / 2, ROUND, ROUND_HIT, ROW_H, flags);
	ui_tip(p, region, tip);
}

static void
draw_wifi(struct panel *p, cairo_t *cr)
{
	static const char *const bars[] = {"wifi", "wifi-1", "wifi-2", "wifi-3"};
	const char *icon = "wifi-off", *title = "Wi-Fi", *state;
	unsigned flags = 0;
	if (!status.has_wifi && status.has_network) {
		icon = "network";
		title = T("Network", "网络");
		state = T("Wired", "有线");
	} else if (!status.has_wifi) {
		state = T("No device", "没有设备");
		flags = UI_FAINT;
	} else if (!status.wifi_on) {
		state = T("Off", "已关闭");
	} else {
		icon = bars[status.wifi_bars & 3];
		title = status.wifi_name[0] ? status.wifi_name : title;
		state = !status.wifi_bars     ? T("No network", "未连接")
		        : status.has_network ? T("Connected", "已连接")
		                             : T("No internet", "不能上网");
		flags = UI_ON;
	}
	char tip[64], whole[160];
	snprintf(whole, sizeof(whole), "%s%s%s", title, T(": ", "："), state);
	copy_str(tip, sizeof(tip), whole);
	draw_tile(p, cr, 0, 0, "wifi", icon, title, state, flags, tip);
}

static void
draw_screenshot(struct panel *p, cairo_t *cr)
{
	const struct win *w = win_focused();
	bool view = !strcmp(settings.picture, "view");
	draw_tile(p, cr, 1, 1, "screenshot", "camera", T("Snapshot", "截图"),
	          view ? T("Whole view", "整个视野") : w ? win_name(w) : T("No window", "没有窗口"), view || w ? 0 : UI_FAINT,
	          T("Save a picture, hold to choose", "存一张图片，按住可以选"));
}

static void
draw_environment(struct panel *p, cairo_t *cr)
{
	int now = env_find(settings.environment);
	const char *name = now < 0 ? T("Off", "关") : status_scenery(T(env_info(now)->en, env_info(now)->zh));
	bool missing = status_no_scenery() != NULL;
	draw_tile(p, cr, 0, 2, "environment", "landscape", T("Scenery", "环境"), missing ? T("Unavailable", "不可用") : name,
	          missing ? UI_FAINT : now < 0 ? 0 : UI_ON, T("Scenery, hold to choose", "环境，按住可以选"));
}

// 3.12, 6.9, 6.10
static void
draw_last_row(struct panel *p, cairo_t *cr)
{
	draw_tile(p, cr, 0, 3, "spaces", "spaces", T("Spaces", "平行空间"), space_name(space_here()), 0, T("Parallel spaces", "平行空间"));
	draw_tile(p, cr, 1, 3, "lock", "lock", T("Lock", "锁定"), lock_has_pin() ? NULL : T("No PIN", "没有密码"), 0,
	          lock_has_pin() ? T("Lock now", "现在锁定") : T("Set a PIN first", "先设一个密码"));
	ui_pill(p, cr, "eyes", "eye", T("Calibrate eyes", "校准眼睛"), setup_eyes_there() ? NULL : T("Unavailable", "不可用"), SLIDER_X, row_y[3],
	        SLIDER_W, ROW_H, setup_eyes_there() ? 0 : UI_FAINT);
	ui_tip(p, "eyes", T("Calibrate the eyes", "校准眼睛"));
	ui_pill(p, cr, "lessons", "lessons", T("Lessons", "教程"), NULL, round_x[0] - ROUND / 2, row_y[3], round_x[1] - round_x[0] + ROUND, ROW_H, 0);
	ui_tip(p, "lessons", T("Learn how things are done", "学一学怎么用"));
}

static void
draw_slider(struct panel *p, cairo_t *cr, const struct slider *s, const char *icon, const char *tip)
{
	ui_slider(p, cr, s->region, icon, slider_value(s), SLIDER_X, row_y[s->row], SLIDER_W, ROW_H, s->missing() ? UI_FAINT : 0);
	ui_tip(p, s->region, tip);
}

static void
draw_cycle(struct panel *p, cairo_t *cr, const struct cycle *c)
{
	char tip[64];
	int at = cycle_at(c);
	snprintf(tip, sizeof(tip), T("%s: %s", "%s：%s"), T(c->en, c->zh), T(c->values[at].en, c->values[at].zh));
	draw_round(p, cr, c->side, c->row, c->region, c->values[at].icon, 0, tip);
	// Which of the values it is; where there are two the icon says it.
	for (int i = 0; c->n > 2 && i < c->n; i++) {
		cairo_arc(cr, round_x[c->side] + (i - (c->n - 1) / 2.0) * 8, row_y[c->row] + ROW_H / 2 + 19.5, i == at ? 2.4 : 1.8, 0, 2 * M_PI);
		ui_color(cr, UI_TEXT, i == at ? 1 : 0.4);
		cairo_fill(cr);
	}
}

static void
draw(struct panel *p, cairo_t *cr)
{
	double volume = slider_value(&sliders[0]);
	const char *speaker = volume <= 0 ? "volume-off" : volume < 0.5 ? "volume-low" : "volume";
	ui_region(p, "plate", UI_AREA, PLATE_X, 0, PANEL_W - 2 * PLATE_X, PLATE_H);
	ui_plate(cr, PLATE_X, 0, PANEL_W - 2 * PLATE_X, PLATE_H, 32);
	draw_head(p, cr);
	draw_wifi(p, cr);
	draw_tile(p, cr, 1, 0, "recenter", "recenter", T("Recenter", "窗口归位"), NULL, 0,
	          T("Put the windows in front of you", "把窗口放回面前"));
	draw_slider(p, cr, &sliders[0], status.has_volume ? speaker : "volume-off", T("Volume", "音量"));
	draw_round(p, cr, 0, 0, "room", "room", room ? UI_ON : 0, T("See the room, the crown comes back", "看房间，按旋钮回来"));
	draw_round(p, cr, 1, 0, "dnd", "moon", settings.dnd ? UI_ON : 0,
	           settings.dnd ? T("Do not disturb: on", "免打扰：开") : T("Do not disturb: off", "免打扰：关"));
	draw_tile(p, cr, 0, 1, "bluetooth", "bluetooth", T("Bluetooth", "蓝牙"), T("Unavailable", "不可用"), UI_FAINT,
	          T("Bluetooth", "蓝牙"));
	draw_screenshot(p, cr);
	draw_slider(p, cr, &sliders[1], "sun", T("Brightness", "亮度"));
	draw_environment(p, cr);
	draw_tile(p, cr, 1, 2, "keyboard", "keyboard", T("Keyboard", "键盘"), NULL, keyboard_on() ? UI_ON : 0, T("Keyboard", "键盘"));
	draw_slider(p, cr, &sliders[2], "immersion", T("Immersion", "沉浸度"));
	for (size_t i = 0; i < NCYCLES; i++) {
		draw_cycle(p, cr, &cycles[i]);
	}
	draw_last_row(p, cr);
	ui_round_button(p, cr, "home", "home", PANEL_W / 2, 484, 48, 64, 56, 0);
	ui_tip(p, "home", T("Home", "主页"));
	ui_round_button(p, cr, "close", "close", PANEL_W / 2, 548, 48, 64, 56, 0);
	ui_tip(p, "close", T("Close", "关闭"));
}

static void
shown(struct panel *p, bool on, const char *why)
{
	(void)why;
	if (!on) {
		return;
	}
	// No panel is in view while the room is. And when psl-spaced ends nobody says how a view or a drag has ended.
	room = false;
	for (size_t i = 0; i < NSLIDERS; i++) {
		sliders[i].held = false;
	}
	panel_redraw(p); // nobody says when the keyboard comes and goes, either
}

/*
 * The part.
 */

static struct panel control = {.id = "control", .kind = "control", .w = PANEL_W, .h = PANEL_H, .draw = draw, .click = click, .hold = hold,
                               .drag = drag, .shown = shown};

static void
start(void)
{
	panel_add(&control);
}

// A value that is turned or dragged changes many times a second: only its slider is drawn then.
static void
changed(unsigned what)
{
	static struct status old_status;
	static struct settings old_settings;
	static char old_window[128];
	struct status s = status;
	struct settings t = settings;
	const struct win *w = win_focused();
	const char *name = w ? win_name(w) : "";
	s.volume = old_status.volume;
	s.light = old_status.light;
	s.muted = old_status.muted;
	t.immersion = old_settings.immersion;
	if (what & (CH_SPACES | CH_MODE) || memcmp(&s, &old_status, sizeof(s)) != 0 || memcmp(&t, &old_settings, sizeof(t)) != 0 ||
	    strcmp(old_window, name) != 0) {
		panel_redraw(&control);
	} else {
		for (size_t i = 0; what & (CH_STATUS | CH_SETTINGS) && i < NSLIDERS; i++) {
			panel_redraw_region(&control, sliders[i].region);
		}
		if (what & CH_NOTES) {
			panel_redraw_region(&control, "notes");
		}
	}
	old_status = status;
	old_settings = settings;
	copy_str(old_window, sizeof(old_window), name);
}

static bool
action(const char *name, const char *by)
{
	(void)by;
	if (!strcmp(name, "control")) {
		shell_toggle("control", NULL);
	} else if (!strcmp(name, "room_on")) {
		room = true;
		toast_always("room", T("Press the crown to go back", "按旋钮回来"));
		panel_redraw_region(&control, "room");
	} else if (!strcmp(name, "room_off")) {
		room = false;
		shell_close("toast"); // it would only be seen now
		panel_redraw_region(&control, "room");
	} else {
		return false;
	}
	return true;
}

static void
shots(const char *dir)
{
	struct status before = status;
	struct win win = wins[0];
	ui_shot(&control, dir, "", NULL, NULL);
	ui_shot(&control, dir, "-hot", "window_size", NULL);
	ui_shot(&control, dir, "-down", "volume", "volume");

	copy_str(settings.environment, sizeof(settings.environment), "lake");
	copy_str(settings.picture, sizeof(settings.picture), "view");
	ui_shot(&control, dir, "-scenery", "environment", NULL);
	status.preparing = true;
	ui_shot(&control, dir, "-preparing", NULL, NULL);
	status.preparing = false;
	hold(&control, "environment", 0, 0);
	ui_shot(panel_find("menu"), dir, "-scenery", NULL, NULL);
	hold(&control, "screenshot", 0, 0);
	ui_shot(panel_find("menu"), dir, "-picture", "item:0", NULL);
	menu_close();

	copy_str(settings.window_size, sizeof(settings.window_size), "small");
	copy_str(settings.pointing, sizeof(settings.pointing), "head");
	settings.dnd = room = true;
	copy_str(status.wifi_name, sizeof(status.wifi_name), "The guest network on the second floor");
	copy_str(wins[0].title, sizeof(wins[0].title), "A document with a very long title.pdf");
	wins[0].app[0] = 0;
	status.now = (struct tm){.tm_year = 126, .tm_mon = 8, .tm_mday = 30, .tm_hour = 20, .tm_min = 48, .tm_wday = 3};
	status.battery = 100;
	status.charging = true;
	status.has_light = true;
	status.light = 1;
	status.volume = 0;
	ui_shot(&control, dir, "-long", "wifi", NULL);

	memset(&status, 0, sizeof(status));
	status.now = before.now;
	copy_str(status.surroundings, sizeof(status.surroundings), "no");
	settings.picture[0] = settings.environment[0] = 0;
	settings.dnd = room = false;
	settings.immersion = 0;
	wins[0].focus = false;
	ui_shot(&control, dir, "-bare", NULL, NULL);
	ui_shot(&control, dir, "-bare-hot", "bluetooth", NULL);
	status = before;
	wins[0] = win;
	settings.immersion = 0.5;
	copy_str(settings.window_size, sizeof(settings.window_size), "large");
	copy_str(settings.pointing, sizeof(settings.pointing), "eyes");
}

const struct part part_control = {.name = "control", .start = start, .changed = changed, .action = action, .shots = shots};
