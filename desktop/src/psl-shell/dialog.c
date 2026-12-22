// SPDX-License-Identifier: BSL-1.0
/*
 * dialog.c - questions that must be answered, the panel to shut down or restart, and the power key
 * (05-shell.md 3.7 and 9.7).
 */
#define _GNU_SOURCE
#include "shell.h"

#include <fcntl.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <systemd/sd-bus.h>

/*
 * Questions. One is asked, the others wait. A dialog stops everything else, so one that nobody can answer must not
 * exist: whatever takes it away counts as the answer -1, and then the next one comes.
 */

#define MAX_WAITING 8
#define PAUSE 0.3 // seconds between two dialogs: a hasty second pinch must not answer the next one

#define DIALOG_W 480.0
#define PAD 32.0
#define INNER (DIALOG_W - 2 * PAD)
#define BUTTON_H 56.0
#define GAP 12.0

static const struct ui_text title_style = {.size = 20, .weight = 700, .lines = 3};
static const struct ui_text text_style = {.size = 16, .weight = 400, .rgb = UI_TEXT2, .lines = 12};

struct question
{
	char title[160], text[1024], buttons[3][64];
	int n, red;
	void (*answer)(int button, void *data);
	void *data;
};
static struct question questions[1 + MAX_WAITING];
static int nquestions;
static bool asking;  // the first one is on show
static bool leaving; // the one before was hidden, psl-spaced has not confirmed it yet
static int next_timer;

static struct panel dialog;

// The buttons stand in a row when their texts fit, otherwise on top of each other.
static bool
stacked(const struct question *q)
{
	double w = (INNER - GAP * (q->n - 1)) / q->n - 25;
	for (int i = 0; i < q->n; i++) {
		if (ui_text_width(q->buttons[i], (struct ui_text){.size = 16, .weight = 600}) > w) {
			return true;
		}
	}
	return false;
}

// Draws the question; without cr it only says how high it is.
static double
lay_out(const struct question *q, struct panel *p, cairo_t *cr)
{
	double y = PAD;
	y += cr ? ui_text(cr, q->title, PAD, y, INNER, title_style) : ui_text_height(q->title, INNER, title_style);
	if (q->text[0]) {
		y += 10;
		y += cr ? ui_text(cr, q->text, PAD, y, INNER, text_style) : ui_text_height(q->text, INNER, text_style);
	}
	y = ceil(y) + 28;
	bool column = stacked(q);
	double w = column ? INNER : (INNER - GAP * (q->n - 1)) / q->n;
	for (int i = 0; i < q->n; i++) {
		if (cr) {
			char region[32];
			snprintf(region, sizeof(region), "button:%d", i);
			ui_text_button(p, cr, region, q->buttons[i], column ? PAD : PAD + i * (w + GAP), y, w, BUTTON_H,
			               i == q->red ? UI_RED : q->n == 1 ? UI_ON : 0);
		}
		y += column && i < q->n - 1 ? BUTTON_H + GAP : 0;
	}
	return y + BUTTON_H + PAD;
}

static void
dialog_draw(struct panel *p, cairo_t *cr)
{
	ui_region(p, "plate", UI_AREA, 0, 0, p->w, p->h);
	ui_plate(cr, 0, 0, p->w, p->h, 20);
	lay_out(&questions[0], p, cr);
}

static void
ask(void *data)
{
	(void)data;
	next_timer = 0;
	if (!nquestions) {
		panel_drop(&dialog); // its picture takes room at psl-spaced
		return;
	}
	asking = true;
	panel_size(&dialog, DIALOG_W, lay_out(&questions[0], NULL, NULL));
	panel_add(&dialog);
	panel_redraw(&dialog);
	panel_show(&dialog, NULL);
}

static void
answered(int button)
{
	struct question q = questions[0];
	memmove(&questions[0], &questions[1], (size_t)--nquestions * sizeof(q));
	asking = false;
	leaving = dialog.on;
	panel_hide(&dialog);
	ui_timer_stop(&next_timer);
	next_timer = ui_timer(PAUSE, ask, NULL);
	if (q.answer) {
		q.answer(button, q.data);
	}
}

void
dialog_ask(const char *title, const char *text, const char *const buttons[], int n, int red,
           void (*answer)(int button, void *data), void *data)
{
	struct question q = {.n = n > 3 ? 3 : n, .red = red, .answer = answer, .data = data}, old = {0};
	if (n < 1) {
		return;
	}
	copy_str(q.title, sizeof(q.title), title);
	copy_str(q.text, sizeof(q.text), text ? text : "");
	for (int i = 0; i < q.n; i++) {
		copy_str(q.buttons[i], sizeof(q.buttons[i]), buttons[i]);
	}
	int first = asking ? 1 : 0;
	if (nquestions - first >= MAX_WAITING) {
		old = questions[first];
		memmove(&questions[first], &questions[first + 1], (size_t)(--nquestions - first) * sizeof(q));
	}
	questions[nquestions++] = q;
	if (!asking && !next_timer) {
		ask(NULL);
	}
	if (old.answer) {
		old.answer(-1, old.data);
	}
}

void
dialog_withdraw(const void *data)
{
	int i = 0;
	while (i < nquestions && questions[i].data != data) {
		i++;
	}
	if (i == nquestions) {
		return;
	}
	if (i == 0 && asking) {
		answered(-1);
		return;
	}
	struct question q = questions[i];
	memmove(&questions[i], &questions[i + 1], (size_t)(--nquestions - i) * sizeof(q));
	if (q.answer) {
		q.answer(-1, q.data);
	}
}

static void
dialog_click(struct panel *p, const char *region, double x, double y)
{
	(void)p;
	(void)x;
	(void)y;
	int i;
	if (asking && sscanf(region, "button:%d", &i) == 1 && i >= 0 && i < questions[0].n) {
		answered(i);
	}
}

static void
dialog_shown(struct panel *p, bool on, const char *why)
{
	if (on) {
		leaving = false;
		if (!asking) {
			panel_hide(p); // nobody has asked anything
		}
	} else if (leaving) {
		leaving = false;
	} else if (asking && strcmp(why, "room") != 0 && !panel_wanted(p)) { // wanted: that was the one before
		answered(-1);
	}
}

// A pinch that took a little longer is a click as well.
static struct panel dialog = {
    .id = "dialog", .kind = "dialog", .draw = dialog_draw, .click = dialog_click, .hold = dialog_click, .shown = dialog_shown};

/*
 * Shut down or restart: a knob in a groove that has to be pulled far to one side, so that it does not happen by
 * accident.
 */

#define POWER_W 306.0
#define POWER_H 160.0
#define GROOVE_H 64.0
#define KNOB 54.0
#define MARGIN ((GROOVE_H - KNOB) / 2)
#define TRAVEL (POWER_W / 2 - MARGIN - KNOB / 2) // from the middle to where the knob stops
#define ENOUGH 118.0                             // let go here or further out: do it
#define END_W 98.0                               // of the regions at both ends
#define IDLE_S 10.0
#define QUIET 20.0 // pulled so far, only what will happen is written

static double knob; // middle of the knob, from the middle of the groove to the right (dp)
static bool held;
static int idle_timer, back_timer, drop_timer;

static struct panel power;

static void
power_drop(void *data)
{
	(void)data;
	drop_timer = 0;
	panel_drop(&power);
}

static void
power_close(void)
{
	ui_timer_stop(&idle_timer);
	ui_timer_stop(&back_timer);
	panel_hide(&power);
	ui_timer_stop(&drop_timer);
	drop_timer = ui_timer(2, power_drop, NULL);
}

static void power_idle(void *data);

static void
power_wait(void)
{
	ui_timer_stop(&idle_timer);
	idle_timer = ui_timer(IDLE_S, power_idle, NULL);
}

static void
power_idle(void *data)
{
	(void)data;
	idle_timer = 0;
	if (power.down[0]) {
		power_wait(); // it must not vanish from between the fingers
	} else {
		power_close();
	}
}

static void
power_reset(void)
{
	ui_timer_stop(&drop_timer);
	ui_timer_stop(&back_timer);
	knob = 0;
	held = false;
	panel_redraw(&power);
	power_wait();
}

void
power_open(void)
{
	panel_add(&power);
	power_reset();
	panel_show(&power, NULL);
}

static void
power_shown(struct panel *p, bool on, const char *why)
{
	(void)p;
	if (on) {
		power_reset();
	} else if (strcmp(why, "room") != 0 && strcmp(why, "asked") != 0) { // "asked" was power_close(), and it may be open again
		power_close();
	}
}

static void
power_hover(struct panel *p)
{
	panel_redraw(p); // the words at the ends come and go
	if (!held) {
		power_wait();
	}
}

// The icon at one end and, while the groove is looked at, what it stands for.
static void
draw_end(cairo_t *cr, bool right, double icon, double word)
{
	double cx = right ? POWER_W - 32 : 32, cy = GROOVE_H / 2;
	ui_icon(cr, right ? "power" : "restart", cx, cy, 24, UI_TEXT, icon);
	if (word > 0) {
		struct ui_text st = {.size = 14, .weight = 600, .rgb = UI_TEXT2, .alpha = word, .align = right ? UI_RIGHT : UI_LEFT};
		ui_text_mid(cr, right ? T("Shut down", "关机") : T("Restart", "重启"), right ? cx - 16 - 78 : cx + 16, cy, 78, st);
	}
}

// Behind the knob: the colour of what will happen, and its name.
static void
draw_trail(cairo_t *cr, double cx)
{
	bool right = knob > 0, enough = fabs(knob) >= ENOUGH;
	double part = fmin(fabs(knob) / ENOUGH, 1), word_alpha = fmin((fabs(knob) - QUIET) / QUIET, 1);
	double x0 = right ? MARGIN : cx - KNOB / 2, x1 = right ? cx + KNOB / 2 : POWER_W - MARGIN;
	ui_box(cr, x0, MARGIN, x1 - x0, KNOB, KNOB / 2, right ? UI_DANGER : UI_ACCENT, enough ? 1 : 0.75 * part);
	if (word_alpha <= 0) {
		return;
	}
	double t0 = right ? 16 : cx + KNOB / 2 + 8, t1 = right ? cx - KNOB / 2 - 8 : POWER_W - 16;
	const char *word = enough ? (right ? T("Let go to shut down", "松开就关机") : T("Let go to restart", "松开就重启"))
	                          : (right ? T("Shut down", "关机") : T("Restart", "重启"));
	struct ui_text st = {.size = 15, .weight = 600, .alpha = word_alpha, .align = UI_CENTER};
	ui_text_mid(cr, word, t0, GROOVE_H / 2, t1 - t0, st);
}

static void
draw_knob(struct panel *p, cairo_t *cr, double cx)
{
	bool grip = held || p->down[0];
	double d = KNOB * (grip ? 0.96 : 1), cy = GROOVE_H / 2;
	ui_box(cr, cx - d / 2, cy - d / 2, d, d, d / 2, UI_TEXT, 1);
	if (fabs(knob) >= ENOUGH) {
		ui_icon(cr, knob > 0 ? "power" : "restart", cx, cy, 26, knob > 0 ? UI_DANGER : UI_ACCENT, 1);
	} else {
		ui_icon(cr, "chevron-left", cx - 9, cy, 20, UI_PLATE, 1);
		ui_icon(cr, "chevron-right", cx + 9, cy, 20, UI_PLATE, 1);
	}
}

static void
power_draw(struct panel *p, cairo_t *cr)
{
	// All of the groove can be grabbed: the ends too, that is where one looks.
	ui_region(p, "restart", UI_SLIDER, 0, 0, END_W, GROOVE_H);
	ui_region(p, "knob", UI_SLIDER, END_W, 0, POWER_W - 2 * END_W, GROOVE_H);
	ui_region(p, "off", UI_SLIDER, POWER_W - END_W, 0, END_W, GROOVE_H);
	bool looked_at = held || (p->hot[0] && !ui_hot(p, "close"));
	double cx = POWER_W / 2 + knob, rest = fmax(1 - fabs(knob) / QUIET, 0);
	ui_plate(cr, 0, 0, POWER_W, GROOVE_H, GROOVE_H / 2);
	draw_end(cr, false, knob > 0 ? rest : 1, looked_at ? rest : 0);
	draw_end(cr, true, knob < 0 ? rest : 1, looked_at ? rest : 0);
	if (knob != 0) {
		draw_trail(cr, cx);
	}
	draw_knob(p, cr, cx);
	if (looked_at) {
		ui_ring(cr, 0, 0, POWER_W, GROOVE_H, GROOVE_H / 2);
	}
	ui_round_button(p, cr, "close", "close", POWER_W / 2, POWER_H - 28, 48, 64, 56, 0);
}

static const char *const verbs[] = {"reboot", "poweroff"}; // of systemctl

// data: one of the verbs
static void
power_done(int result, const char *out, void *data)
{
	bool off = data == verbs[1];
	if (result == 0) {
		toast_icon(off ? "power" : "restart", off ? T("Shutting down", "正在关机") : T("Restarting", "正在重启"));
		return;
	}
	fprintf(stderr, "psl-shell: %s: %s\n", verbs[off], out[0] ? out : "failed");
	if (strcasestr(out, "authentication") || strcasestr(out, "denied") || strcasestr(out, "not permitted")) {
		toast_icon("warning", off ? T("You are not allowed to shut down this device", "当前用户没有关机的权限")
		                          : T("You are not allowed to restart this device", "当前用户没有重启的权限"));
	} else {
		toast_icon("warning", off ? T("The system refused to shut down", "系统拒绝了关机请求")
		                          : T("The system refused to restart", "系统拒绝了重启请求"));
	}
}

// systemctl asks logind, and polkit lets the user of the active seat do it without a password.
static void
power_do(bool off)
{
	const char *cmd = getenv("PSL_SHELL_SYSTEMCTL");
	const char *const argv[] = {"sh", "-c", "exec \"$0\" \"$1\" 2>&1", cmd && cmd[0] ? cmd : "systemctl", verbs[off], NULL};
	if (!ui_spawn(argv, power_done, (void *)verbs[off])) {
		power_done(-1, "cannot be started", (void *)verbs[off]);
	}
}

static void
knob_back(void *data)
{
	(void)data;
	back_timer = 0;
	knob = fabs(knob) < 2 ? 0 : knob * 0.6;
	if (knob != 0) {
		back_timer = ui_timer(0.016, knob_back, NULL);
	}
	panel_redraw(&power);
}

static void
power_drag(struct panel *p, const char *region, enum ui_phase phase, double x, double y, double dx, double dy)
{
	(void)region;
	(void)x;
	(void)y;
	(void)dy;
	if (!p->on) {
		return; // it was taken away from between the fingers: whatever comes now is not meant any more
	}
	ui_timer_stop(&idle_timer);
	ui_timer_stop(&back_timer);
	held = phase == UI_BEGIN || phase == UI_MOVE;
	if (phase != UI_CANCEL) {
		knob = fmin(fmax(dx, -TRAVEL), TRAVEL);
	}
	panel_redraw(p);
	if (held) {
		return;
	}
	if (phase == UI_END && fabs(knob) >= ENOUGH) {
		power_close();
		power_do(knob > 0);
	} else {
		knob_back(NULL);
		power_wait();
	}
}

static void
power_click(struct panel *p, const char *region, double x, double y)
{
	(void)p;
	(void)x;
	(void)y;
	if (!strcmp(region, "close")) {
		power_close();
	}
}

static struct panel power = {.id = "power",
                             .kind = "power",
                             .w = POWER_W,
                             .h = POWER_H,
                             .draw = power_draw,
                             .click = power_click,
                             .hold = power_click,
                             .drag = power_drag,
                             .hover = power_hover,
                             .shown = power_shown};

/*
 * The power key opens that panel, so logind must not switch the device off when it is pressed. The lock is a file
 * descriptor; it holds until this program ends.
 */

static sd_bus *bus;
static bool key_answered;

static int
on_inhibit(sd_bus_message *m, void *data, sd_bus_error *err)
{
	(void)data;
	(void)err;
	int fd;
	key_answered = true;
	if (sd_bus_message_is_method_error(m, NULL)) {
		const sd_bus_error *e = sd_bus_message_get_error(m);
		fprintf(stderr, "psl-shell: the power key stays with logind: %s\n", e->message ? e->message : e->name);
	} else if (sd_bus_message_read(m, "h", &fd) < 0 || fcntl(fd, F_DUPFD_CLOEXEC, 3) < 0) { // the message closes its own
		fprintf(stderr, "psl-shell: the power key stays with logind: its lock cannot be kept\n");
	}
	return 0;
}

static void
on_bus(int fd, short revents, void *data)
{
	(void)revents;
	(void)data;
	int r;
	do {
		r = sd_bus_process(bus, NULL);
	} while (r > 0 && !key_answered);
	if (r < 0 || key_answered) {
		ui_unwatch(fd);
		bus = sd_bus_close_unref(bus);
		return;
	}
	ui_watch(fd, (short)sd_bus_get_events(bus), on_bus, NULL);
}

static void
take_power_key(void)
{
	int r = sd_bus_open_system(&bus);
	if (r >= 0) {
		r = sd_bus_call_method_async(bus, NULL, "org.freedesktop.login1", "/org/freedesktop/login1", "org.freedesktop.login1.Manager",
		                             "Inhibit", on_inhibit, NULL, "ssss", "handle-power-key", "psl-shell", "Shows a panel to shut down or restart",
		                             "block");
	}
	if (r < 0) {
		fprintf(stderr, "psl-shell: the power key stays with logind: %s\n", strerror(-r));
		bus = sd_bus_close_unref(bus);
		return;
	}
	ui_watch(sd_bus_get_fd(bus), (short)sd_bus_get_events(bus), on_bus, NULL);
}

static void
start(void)
{
	take_power_key();
}

static bool
action(const char *name, const char *by)
{
	(void)by;
	if (strcmp(name, "power") != 0) {
		return false;
	}
	power_open();
	return true;
}

static bool
command(int argc, char **argv)
{
	return argc == 1 && action(argv[0], "program");
}

/*
 * Pictures.
 */

static void
dialog_shot(const char *dir, const char *suffix, const char *hot, const char *title, const char *text, const char *const buttons[],
            int n, int red)
{
	dialog_ask(title, text, buttons, n, red, NULL, NULL);
	ui_shot(&dialog, dir, suffix, hot, NULL);
	nquestions = 0;
	asking = false;
}

static void
power_shot(const char *dir, const char *suffix, const char *hot, double at)
{
	knob = at;
	held = at != 0;
	ui_shot(&power, dir, suffix, hot, held ? "knob" : NULL);
}

static void
shots(const char *dir)
{
	const char *const one[] = {T("OK", "好")};
	const char *const end[] = {T("Wait", "再等等"), T("End it", "强制结束")};
	const char *const three[] = {T("Cancel", "取消"), T("Close all", "全部关闭"), T("Minimise all", "全部最小化")};
	const char *const wide[] = {T("Keep the windows where they are", "把所有的窗口都留在原来的地方不动"), T("Put them in front of me", "把它们全部放到我的面前来"), T("Cancel", "取消")};
	const char *busy = T("Text Editor does not answer. What has not been saved will be lost when it is ended.",
	                     "“文本编辑器”没有反应。强制结束后，没有保存的内容会丢失。");
	dialog_shot(dir, "", NULL, T("End this application?", "要强制结束这个应用吗？"), busy, end, 2, 1);
	dialog_shot(dir, "-hot", "button:0", T("End this application?", "要强制结束这个应用吗？"), busy, end, 2, 1);
	dialog_shot(dir, "-red", "button:1", T("End this application?", "要强制结束这个应用吗？"), busy, end, 2, 1);
	dialog_shot(dir, "-one", NULL, T("There is no room for more windows", "放不下更多窗口了"), NULL, one, 1, -1);
	dialog_shot(dir, "-one-hot", "button:0", T("There is no room for more windows", "放不下更多窗口了"), NULL, one, 1, -1);
	dialog_shot(dir, "-three", "button:2", T("Close all windows?", "关闭所有窗口？"), T("Three windows are open.", "现在有 3 个窗口。"), three, 3, 1);
	dialog_shot(dir, "-column", "button:1", T("A question with a title that is so long that it takes two lines", "一个标题很长很长很长很长的问题，一行放不下，要用两行才能放下"),
	            T("One line.\nAnother line after it.\n\nThe texts of the buttons do not fit next to each other, so the buttons are on top of each other.",
	              "第一行。\n第二行。\n\n按钮上的文字放不进一行，所以按钮一个在一个上面。"),
	            wide, 3, -1);
	panel_drop(&dialog);

	power_shot(dir, "", NULL, 0);
	power_shot(dir, "-hot", "knob", 0);
	power_shot(dir, "-close", "close", 0);
	power_shot(dir, "-right-a-little", "knob", 24);
	power_shot(dir, "-right", "knob", 80);
	power_shot(dir, "-right-enough", "knob", TRAVEL);
	power_shot(dir, "-left", "knob", -80);
	power_shot(dir, "-left-enough", "knob", -TRAVEL);
}

const struct part part_dialog = {.name = "dialog", .start = start, .action = action, .command = command, .shots = shots};
