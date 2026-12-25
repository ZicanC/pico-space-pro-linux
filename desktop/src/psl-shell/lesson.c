// SPDX-License-Identifier: BSL-1.0
/*
 * lesson.c - the lessons: a small card says what to do next, on the real desktop (desktop/docs/05-shell.md 6.10, 9.14).
 */
#define _GNU_SOURCE
#include "../shell-proto/shell_proto.h"
#include "shell.h"
#include "typing.h"

#include <glib.h>
#include <stdio.h>
#include <string.h>

enum step
{
	S_NONE, // there are no lessons
	S_HOME,
	S_OPEN,
	S_MOVE, // from here to S_CLOSE there has to be a window
	S_SIZE, // and here one that can have another size (3.3)
	S_CLOSE,
	S_TYPE,
	S_BACK,
};
#define STEPS S_BACK
static const struct
{
	const char *en, *zh;           // what it is about
	const char *text_en, *text_zh; // what to do
	const char *head_en, *head_zh; // the same when the head points, or NULL: nothing in it is about looking
} steps[] = {
    [S_HOME] = {"Open the home page", "打开主页", "Hold up a hand and look at the palm. Pinch when a house comes up.",
                "抬起手，看着手心，小房子出来以后捏一下", "Hold up a hand and put the dot on the palm. Pinch when a house comes up.",
                "抬起手，把圆点对准手心，小房子出来以后捏一下"},
    [S_OPEN] = {"Open an application", "打开应用", "Look at an icon and pinch.", "看着一个图标，捏一下", "Put the dot on an icon and pinch.",
                "把圆点对准一个图标，捏一下"},
    [S_MOVE] = {"Move a window", "移动窗口", "Hold the icon below a window with a pinch, and move your hand.",
                "捏住窗口下面的图标，移动窗口", NULL, NULL},
    [S_SIZE] = {"Change its size", "拉大拉小", "Look just outside a corner of the window, pinch the drop and pull.",
                "看着窗口一个角的外面，出来一个水滴。\n捏住它，拉大拉小", "Put the dot just outside a corner of the window, pinch the drop and pull.",
                "把圆点对准窗口一个角的外面，\n出来一个水滴。捏住它，拉大拉小"},
    [S_CLOSE] = {"Close it", "关掉窗口", "Look at the icon, then at the red cross that comes up on its left, and pinch.",
                 "看着窗口下面的图标，左边出来一个红叉。看着红叉，捏一下", "Put the dot on the icon, then on the red cross that comes up on its left. Pinch.",
                 "把圆点对准窗口下面的图标，左边出来一个红叉。对准红叉，捏一下"},
    [S_TYPE] = {"Type", "打字", "Look at a key and pinch, or press it with a finger.", "看着一个键捏一下，或者直接用手指按",
                "Put the dot on a key and pinch, or press it with a finger.", "把圆点对准一个键捏一下，\n或者直接用手指按"},
    [S_BACK] = {"Back in front of you", "回到面前", "Hold the crown on the right of the headset: the windows come back.",
                "按住头显右边的旋钮，窗口回到面前", NULL, NULL},
};

#define W 480.0
#define H 128.0
#define DONE_S 1.0 // how long "well done" stays

static struct panel panel;
static enum step step;
static bool done;       // this step: the next one comes in a moment
static int timer;
static bool by_palm;    // the last home action came from the button at the hand
static char opened[64]; // the application whose icon has been clicked in this step, or ""

// Whether there is a window for this step, also one that is out of sight while the room is looked at.
static bool
window_for(enum step which)
{
	bool any = false;
	for (int i = 0; i < MAX_WINS; i++) {
		const struct win *w = &wins[i];
		const struct app *a = app_find(w->app);
		any = any || (w->used && !w->min && win_here(w) && !(which == S_SIZE && a && a->fixed));
	}
	return any;
}

// This step, or the next one that can be done.
static enum step
possible(enum step which)
{
	if (which == S_SIZE && !window_for(S_SIZE)) {
		which = S_CLOSE;
	}
	return which >= S_MOVE && which <= S_CLOSE && !window_for(which) ? S_TYPE : which;
}

static void
close_panels(void)
{
	static const char *const others[] = {"library", "control", "tasks", "notes", "spaces"};
	for (size_t i = 0; i < sizeof(others) / sizeof(others[0]); i++) {
		shell_close(others[i]);
	}
}

/*
 * What is typed in the lesson about it goes to no application. It stands in the lowest strip of the keyboard (9.8).
 */

#define KEYS 2 // so many keys, then it is done
static char written[128];
static int nkeys;

static void
write_key(xkb_keysym_t sym, bool shift, bool ctrl)
{
	(void)shift;
	size_t len = strlen(written);
	char letter[8] = "";
	if (sym == XKB_KEY_BackSpace && len) {
		*g_utf8_prev_char(written + len) = 0;
	} else if (typing_is_char(sym) && !ctrl) {
		xkb_keysym_to_utf8(sym, letter, sizeof(letter));
		len = len + sizeof(letter) > sizeof(written) ? 0 : len;
		copy_str(written + len, sizeof(written) - len, letter);
	}
	keyboard_field_changed(false);
}

static void
write_composing(void)
{
	// the keyboard shows it
}

static const char *
write_before(void)
{
	return written;
}

static const struct own writing = {.key = write_key, .composing = write_composing, .before = write_before};

static void
set_writing(bool on)
{
	static bool is_on;
	if (is_on == on) {
		return;
	}
	is_on = on;
	written[0] = 0;
	nkeys = 0;
	typing_own(HOLD_LESSON, on ? &writing : NULL);
	if (on) {
		close_panels(); // it would stand in front of them
		keyboard_call(); // also when there is a real one
	} else {
		keyboard_dismiss();
	}
}

void
lessons_end(void)
{
	if (step == S_NONE) {
		return;
	}
	step = S_NONE;
	done = false;
	ui_timer_stop(&timer);
	set_writing(false);
	bars_mark(NULL);
	panel_hide(&panel);
	notes_quiet(QUIET_LESSONS, false);
}

static void
go(enum step to)
{
	ui_timer_stop(&timer);
	if (!strcmp(panel.down, "skip")) {
		panel_press_over(&panel); // it is meant for the step that was read
	}
	done = by_palm = false;
	opened[0] = 0;
	step = possible(to);
	bars_mark(step == S_MOVE ? "move" : step == S_CLOSE ? "close" : NULL);
	set_writing(step == S_TYPE);
	panel_redraw(&panel);
}

// Both of them stop the timer: "Skip" may be clicked while "well done" is there.
static void
next(void *data)
{
	(void)data;
	if (step == STEPS) {
		lessons_end();
	} else {
		go(step + 1);
	}
}

static void
did(enum step which)
{
	if (step == which && !done) {
		done = true;
		timer = ui_timer(DONE_S, next, NULL);
		bars_mark(NULL);
		panel_redraw(&panel);
	}
}

/*
 * What it looks like.
 */

static void
draw(struct panel *p, cairo_t *cr)
{
	const double bw = 112, bh = 48, bx = W - 20 - bw, x = 28, w = bx - 16 - x, title_y = 53;
	bool head = !setup_eyes_point() && steps[step].head_en;
	struct ui_text small = {.size = 14, .weight = 400, .rgb = UI_TEXT2}, title = {.size = 20, .weight = 700};
	struct ui_text body = {.size = 16, .weight = 400, .rgb = UI_TEXT2, .lines = 2};
	char number[48];
	if (step == S_NONE) {
		return;
	}
	ui_plate(cr, 0, 0, W, H, 32);
	snprintf(number, sizeof(number), T("Step %d of %d", "第 %d 步，共 %d 步"), (int)step, (int)STEPS);
	ui_text_mid(cr, number, x, 27, w, small);
	if (done) {
		ui_icon(cr, "check", x + 11, title_y, 24, UI_TEXT, 1);
		ui_text_mid(cr, T("Well done", "对了"), x + 30, title_y, w - 30, title);
	} else {
		ui_text_mid(cr, T(steps[step].en, steps[step].zh), x, title_y, w, title);
	}
	const char *text = head ? T(steps[step].head_en, steps[step].head_zh) : T(steps[step].text_en, steps[step].text_zh);
	ui_text(cr, text, x, 71, w, body);
	ui_text_button(p, cr, "skip", T("Skip", "跳过"), bx, 12, bw, bh, 0);
	ui_text_button(p, cr, "stop", T("Stop", "结束"), bx, 68, bw, bh, 0);
}

static void
click(struct panel *p, const char *region, double x, double y)
{
	(void)p;
	(void)x;
	(void)y;
	if (step != S_NONE && !strcmp(region, "skip")) {
		next(NULL);
	} else if (!strcmp(region, "stop")) {
		lessons_end();
	}
}

static void
shown(struct panel *p, bool on, const char *why_not)
{
	(void)why_not;
	if (!on && !panel_wanted(p)) {
		lessons_end(); // somebody else has closed it
	}
}

static struct panel panel = {.id = "lesson", .kind = "lesson", .w = W, .h = H, .draw = draw, .click = click, .hold = click,
                             .shown = shown};

/*
 * For the other parts.
 */

void
lessons_begin(void)
{
	if (shell_mode != MODE_OPEN) {
		return;
	}
	close_panels();
	setup_card_end(); // it is in the same place
	notes_quiet(QUIET_LESSONS, true);
	go(S_HOME);
	panel_add(&panel);
	panel_show(&panel, NULL);
}

bool
lessons_on(void)
{
	return step != S_NONE;
}

void
lessons_home(void)
{
	if (by_palm) {
		did(S_HOME);
	}
}

void
lessons_opens(const struct app *a)
{
	if (step == S_OPEN) {
		copy_str(opened, sizeof(opened), a->id);
		shell_changed(CH_WINS); // its window may be in front already
	}
}

void
lessons_key(void)
{
	if (step == S_TYPE && ++nkeys >= KEYS) {
		did(S_TYPE);
	}
}

void
lessons_keyboard_gone(void)
{
	if (step == S_TYPE && !done) {
		next(NULL); // the user has put it away, or has opened a panel
	}
}

/*
 * The part.
 */

static void
message(const struct sm_msg *m)
{
	const char *v = m->verb, *name = sm_get_or(m, "name", ""), *by = sm_get_or(m, "by", ""), *id = sm_get_or(m, "id", "");
	if (!strcmp(v, "action") && !strcmp(name, "home")) {
		by_palm = !strcmp(by, "palm"); // comes before "shown" of the library
	} else if (!strcmp(v, "action") && !strcmp(name, "recenter") && !strcmp(by, "key")) {
		did(S_BACK);
	} else if (!strcmp(v, "moved") && win_find(id)) { // the dock and the keyboard can be moved, too
		did(S_MOVE);
	} else if (!strcmp(v, "resize") && !strcmp(sm_get_or(m, "phase", ""), "end")) {
		did(S_SIZE);
	} else if (!strcmp(v, "gone")) {
		did(S_CLOSE);
	} else if (!strcmp(v, "eyes")) {
		panel_redraw(&panel); // the text says what points
	}
}

static void
changed(unsigned what)
{
	if (step == S_NONE) {
		return;
	}
	const struct app *a = app_find(opened);
	struct win *list[MAX_WINS];
	int n = a && step == S_OPEN ? win_of_app(a, list, MAX_WINS) : 0;
	for (int i = 0; i < n; i++) {
		if (list[i]->visible && list[i]->focus) {
			did(S_OPEN);
		}
	}
	if (!done && possible(step) != step) {
		go(step);
	}
	if (what & CH_SETTINGS) {
		panel_redraw(&panel);
	}
}

static bool
command(int argc, char **argv)
{
	if (argc != 1 || strcmp(argv[0], "lessons") != 0) {
		return false;
	}
	lessons_begin();
	return true;
}

static void
shots(const char *dir)
{
	static const char *const names[] = {[S_HOME] = "-1",  [S_OPEN] = "-2", [S_MOVE] = "-3", [S_SIZE] = "-4",
	                                    [S_CLOSE] = "-5", [S_TYPE] = "-6", [S_BACK] = "-7"};
	static const char *const head_names[] = {[S_HOME] = "-1-head", [S_OPEN] = "-2-head", [S_SIZE] = "-4-head",
	                                         [S_CLOSE] = "-5-head", [S_TYPE] = "-6-head"};
	for (step = S_HOME; step <= STEPS; step++) {
		ui_shot(&panel, dir, names[step], NULL, NULL);
	}
	char pointing[sizeof(settings.pointing)];
	copy_str(pointing, sizeof(pointing), settings.pointing);
	copy_str(settings.pointing, sizeof(settings.pointing), "head");
	for (step = S_HOME; step <= S_TYPE; step++) {
		if (steps[step].head_en) {
			ui_shot(&panel, dir, head_names[step], NULL, NULL);
		}
	}
	copy_str(settings.pointing, sizeof(settings.pointing), pointing);
	step = S_MOVE;
	ui_shot(&panel, dir, "-skip", "skip", NULL);
	ui_shot(&panel, dir, "-stop", "stop", "stop");
	done = true;
	ui_shot(&panel, dir, "-done", NULL, NULL);
	done = false;
	step = S_NONE;
}

const struct part part_lesson = {.name = "lesson", .changed = changed, .command = command, .message = message, .shots = shots};
