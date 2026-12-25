// SPDX-License-Identifier: BSL-1.0
/*
 * notes.c - notifications: the D-Bus service org.freedesktop.Notifications (Desktop Notifications 1.2), the card that
 * pops up when one comes in, and the panel with all of them. 05-shell.md 9.5.
 *
 * What comes in stays in the panel until the user or its program removes it, up to 100. It is not saved.
 */
#define _GNU_SOURCE
#include "shell.h"

#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <glib.h>
#include <math.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <systemd/sd-bus.h>
#include <unistd.h>

#define MAX_NOTES 100
#define MAX_ACTIONS 4
#define PICTURE 96         // pixels; all pictures are kept in this size
#define MAX_SIDE 2048      // pixels of a picture that is taken
#define MAX_FILE (4 << 20) // bytes of a picture that is taken
#define MAX_TEXT (16 << 10) // bytes of a text that are looked at
#define LINE_BREAK "\xe2\x80\xa8" // U+2028: goes to the next line, but does not begin a paragraph

enum closed // reasons, as in the signal NotificationClosed
{
	EXPIRED = 1,
	DISMISSED = 2,
	RECALLED = 3,
};

struct note
{
	uint32_t id;
	time_t when;
	char app[64];   // the program, as it calls itself
	char entry[64]; // id of its application in apps, or ""
	char icon[256]; // a PNG or SVG file, or ""
	char win[32];   // the shell tells about this window in another space: a click leads there. ""
	char title[256], body[1024];
	struct
	{
		char key[64], text[64];
	} actions[MAX_ACTIONS];
	int nactions;
	bool opens;      // it has the action "default": a click on it
	bool critical;
	bool transient;  // it only pops up
	bool resident;   // an action does not remove it
	bool unread;
	bool fresh;      // was unread when the panel opened
	bool waits;      // to pop up: another critical one is there, which stays until somebody has seen to it, or it is quiet
	double expires;  // ui_now() when its program wants it closed; 0: never, or it has happened
	cairo_surface_t *picture; // PICTURE x PICTURE, or NULL
	double height;   // of its card, 0: not known
};
static struct note notes[MAX_NOTES]; // the newest first
static int nnotes;

static struct panel panel, popup;
static uint32_t popup_id; // what pops up, or 0
static int expire_timer;
static bool asking; // the button that clears the panel waits for the second click

static void bus_say_closed(uint32_t id, enum closed why);
static void bus_say_action(uint32_t id, const char *key);
static void place(bool anew);
static double card_room(struct note *n);
static bool card_above(struct note *n);
static bool list_further(void);
static void list_moves(double by);
static void popup_begin(uint32_t id);
static void popup_end(void);

/*
 * The list.
 */

static struct note *
note_find(uint32_t id)
{
	for (int i = 0; id && i < nnotes; i++) {
		if (notes[i].id == id) {
			return &notes[i];
		}
	}
	return NULL;
}

static void
list_changed(void)
{
	bool any = false;
	for (int i = 0; i < nnotes; i++) {
		any = any || !notes[i].transient;
	}
	asking = asking && any; // those that were there may all have been taken back by their programs
	place(false);
	panel_redraw(&panel);
	shell_changed(CH_NOTES);
}

static void
note_remove(struct note *n)
{
	if (card_above(n)) {
		list_moves(-card_room(n));
	}
	if (n->picture) {
		cairo_surface_destroy(n->picture);
	}
	memmove(n, n + 1, (size_t)(&notes[--nnotes] - n) * sizeof(*n));
}

static void
note_close(struct note *n, enum closed why)
{
	uint32_t id = n->id;
	note_remove(n);
	bus_say_closed(id, why);
	if (popup_id == id) {
		popup_end();
	}
	list_changed();
}

// The time that programs have set has come: they are told that their notification is closed, and nothing can be done
// with it any more. It stays in the panel, so that it can still be read.
static void
expire(void *data)
{
	(void)data;
	double now = ui_now(), next = 0;
	bool any = false;
	ui_timer_stop(&expire_timer);
	for (int i = 0; i < nnotes; i++) {
		struct note *n = &notes[i];
		if (!n->expires || n->id == popup_id || n->waits) {
			continue; // a popup that is being looked at can stay longer; this is called again when it ends
		}
		if (n->expires <= now) {
			bool above = card_above(n);
			double room = card_room(n);
			n->expires = n->height = 0;
			n->nactions = 0;
			n->opens = false;
			if (above) {
				list_moves(card_room(n) - room);
			}
			bus_say_closed(n->id, EXPIRED);
			any = true;
		} else if (!next || n->expires < next) {
			next = n->expires;
		}
	}
	if (next) {
		expire_timer = ui_timer(next - now, expire, NULL);
	}
	if (any) {
		list_changed();
	}
}

// Takes over n and puts it in front. One with the id replaces goes away for it. Returns the id.
static uint32_t
note_put(struct note *n, uint32_t replaces)
{
	static uint32_t last;
	struct note *old = note_find(replaces);
	bool further = list_further(); // at the top of the list the new one is to be seen
	if (old) {
		note_remove(old);
	}
	if (nnotes == MAX_NOTES) {
		note_close(&notes[nnotes - 1], EXPIRED);
	}
	n->id = replaces;
	while (!n->id || (!replaces && note_find(n->id))) {
		n->id = ++last;
	}
	memmove(&notes[1], &notes[0], (size_t)nnotes++ * sizeof(notes[0]));
	notes[0] = *n;
	if (further) {
		list_moves(card_room(&notes[0]));
	}
	list_changed();
	expire(NULL);
	return notes[0].id;
}

int
notes_unread(void)
{
	int count = 0;
	for (int i = 0; i < nnotes; i++) {
		count += notes[i].unread && !notes[i].transient;
	}
	return count;
}

/*
 * What is shown for a program.
 */

static struct app *
app_by(const char *entry, const char *name)
{
	for (int i = 0; entry[0] && i < napps; i++) {
		if (!strcasecmp(apps[i].id, entry) || !strcasecmp(apps[i].app_id, entry)) {
			return &apps[i];
		}
	}
	for (int i = 0; name[0] && i < napps; i++) {
		if (!strcasecmp(apps[i].name, name) || !strcasecmp(apps[i].id, name)) {
			return &apps[i];
		}
	}
	return NULL;
}

static const char *
app_name(const struct note *n)
{
	const struct app *a = app_find(n->entry);
	return a ? a->name : n->app[0] ? n->app : T("Notification", "通知");
}

static const char *
icon_of(const struct note *n)
{
	const struct app *a = app_find(n->entry);
	return a && a->icon[0] ? a->icon : n->icon;
}

// A picture has its own place on the right, or that of the icon when there is no icon.
static bool
picture_aside(const struct note *n)
{
	return n->picture && icon_of(n)[0];
}

static void
draw_picture(cairo_t *cr, cairo_surface_t *s, double x, double y, double size, double r)
{
	cairo_save(cr);
	ui_round(cr, x, y, size, size, r);
	cairo_clip(cr);
	cairo_translate(cr, x, y);
	cairo_scale(cr, size / PICTURE, size / PICTURE);
	cairo_set_source_surface(cr, s, 0, 0);
	cairo_pattern_set_filter(cairo_get_source(cr), CAIRO_FILTER_BEST);
	cairo_paint(cr);
	cairo_restore(cr);
}

static void
draw_icon(cairo_t *cr, const struct note *n, double cx, double cy, double size)
{
	if (n->picture && !picture_aside(n)) {
		draw_picture(cr, n->picture, cx - size / 2, cy - size / 2, size, size / 2);
	} else {
		ui_app_icon(cr, icon_of(n), app_name(n), cx, cy, size);
	}
}

/*
 * What the user does with one.
 */

static void
note_opened(struct note *n, const char *from)
{
	struct app *a = app_find(n->entry);
	struct win *w = win_find(n->win);
	uint32_t id = n->id;
	bool resident = n->resident;
	if (n->opens) {
		bus_say_action(id, "default");
	}
	if (w || (a && win_of_app(a, &w, 1) == 0 && win_of_app_any(a, &w, 1) > 0)) {
		win_visit(w, from);
	} else if (a && (!n->opens || w)) { // a program that opens something by itself is not started once more
		app_open(a, from);
	}
	n = note_find(id);
	if (n && !resident) {
		note_close(n, DISMISSED);
	}
}

static void
note_action(struct note *n, int k)
{
	if (k < 0 || k >= n->nactions) {
		return;
	}
	bus_say_action(n->id, n->actions[k].key);
	if (!n->resident) {
		note_close(n, DISMISSED);
	}
}

/*
 * The card that pops up.
 */

#define POPUP_W 400.0
#define POPUP_X 72.0 // of the text
#define POPUP_BODY ((struct ui_text){.size = 14, .weight = 400, .rgb = UI_TEXT2})
#define POPUP_S 5.0     // how long it stays
#define POPUP_MIN_S 1.0 // how long it stays at least, also after it has been looked at

static double popup_left;  // seconds it stays from now on
static double popup_since; // ui_now() since when this runs down; 0: it does not
static int popup_timer;
static bool quiet[QUIETS]; // who does not want anything to pop up
static uint32_t later;     // the last ordinary one that would have popped up meanwhile, or 0

static bool
is_quiet(void)
{
	bool any = false;
	for (int i = 0; i < QUIETS; i++) {
		any = any || quiet[i];
	}
	return any;
}

// What has waited pops up: critical ones first, and of them the one that has waited longest.
static void
popup_next(void)
{
	for (int i = nnotes - 1; i >= 0 && !popup_id && !is_quiet(); i--) {
		if (notes[i].waits) {
			popup_begin(notes[i].id);
		}
	}
	const struct note *n = note_find(later);
	if (!popup_id && !is_quiet()) {
		later = 0;
		if (n && n->unread) {
			popup_begin(n->id);
		}
	}
}

static void
popup_end(void)
{
	struct note *n = note_find(popup_id);
	popup_id = 0;
	popup_since = 0;
	ui_timer_stop(&popup_timer);
	panel_hide(&popup);
	if (n && n->transient) {
		note_close(n, EXPIRED);
	}
	expire(NULL);
	popup_next();
}

static void
popup_over(void *data)
{
	(void)data;
	popup_timer = 0;
	popup_end();
}

// Its time runs down only while it can be seen and nobody looks at it.
static void
popup_count(void)
{
	const struct note *n = note_find(popup_id);
	if (popup_since) {
		popup_left = fmax(popup_left - (ui_now() - popup_since), POPUP_MIN_S);
		popup_since = 0;
	}
	ui_timer_stop(&popup_timer);
	if (n && !n->critical && popup.on && !popup.hot[0]) {
		popup_since = ui_now();
		popup_timer = ui_timer(popup_left, popup_over, NULL);
	}
}

static void
popup_begin(uint32_t id)
{
	struct note *n = note_find(id), *old = note_find(popup_id);
	bool seen = panel.on && !n->transient, busy = old && old != n && old->critical, hush = is_quiet();
	n->waits = n->critical && !seen && (busy || (hush && !n->transient));
	if ((settings.dnd && !n->critical) || seen || busy || hush) {
		if (n->transient && !n->waits) {
			note_close(n, EXPIRED);
		} else if (hush && !quiet[QUIET_LESSONS] && !seen && !settings.dnd && !n->critical) {
			later = id;
		}
		return;
	}
	popup_id = id;
	if (old && old != n && old->transient) {
		note_close(old, EXPIRED);
		n = note_find(id);
	}
	popup_left = POPUP_S;
	popup_since = 0;
	if (n->expires) {
		popup_left = fmin(fmax(n->expires - ui_now(), POPUP_MIN_S), POPUP_S);
	}
	panel_size(&popup, POPUP_W, n->body[0] ? 88 : 72);
	panel_redraw(&popup);
	panel_show(&popup, NULL);
	popup_count();
}

void
notes_quiet(enum quiet who, bool on)
{
	if (quiet[who] == on) {
		return;
	}
	quiet[who] = on;
	if (on && popup_id) { // it comes back, or what has come in by then
		uint32_t id = popup_id;
		struct note *n = note_find(id);
		if (n && !n->transient) {
			n->waits = n->critical;
			later = n->critical || quiet[QUIET_LESSONS] ? later : id;
		}
		popup_end();
	} else if (!on && !popup_id) {
		popup_next();
	}
}

void
notes_elsewhere(const struct win *w, bool asks)
{
	struct note n = {.transient = true, .when = time(NULL)};
	const struct space *s = space_find(w->space);
	char name[sizeof(s->name) + 4];
	if (!s) {
		return;
	}
	copy_str(n.win, sizeof(n.win), w->id);
	copy_str(n.entry, sizeof(n.entry), w->app);
	copy_str(n.title, sizeof(n.title), win_name(w));
	copy_str(name, sizeof(name), space_name(s));
	for (char *end = name + strlen(name);;) { // a long name is cut so that the rest can still be read
		snprintf(n.body, sizeof(n.body), asks ? T("Waiting for your answer in %s", "在“%s”里等你回答")
		                                      : T("Opened a new window in %s", "在“%s”里开了一个新窗口"), name);
		if (end == name || ui_text_width(n.body, POPUP_BODY) <= POPUP_W - 20 - POPUP_X) {
			break;
		}
		end = g_utf8_prev_char(end);
		strcpy(end, "…");
	}
	popup_begin(note_put(&n, 0));
}

// The body on one line.
static void
flat(char *out, size_t size, const char *in)
{
	copy_str(out, size, in);
	for (char *p; (p = strstr(out, LINE_BREAK));) {
		*p = ' ';
		memmove(p + 1, p + strlen(LINE_BREAK), strlen(p + strlen(LINE_BREAK)) + 1);
	}
}

static void
popup_draw(struct panel *p, cairo_t *cr)
{
	const struct note *n = note_find(popup_id);
	if (!n) {
		return;
	}
	ui_region(p, "popup", UI_BUTTON, 0, 0, p->w, p->h);
	bool hot = ui_hot(p, "popup") || ui_down(p, "popup");
	double cy = p->h / 2, x = POPUP_X, right = p->w - 20;
	ui_plate(cr, 0, 0, p->w, p->h, 28);
	if (hot) {
		ui_box(cr, 0, 0, p->w, p->h, 28, UI_TILE_HOT, 0.7);
		ui_ring(cr, 0, 0, p->w, p->h, 28);
	} else if (n->critical) {
		ui_round(cr, 1, 1, p->w - 2, p->h - 2, 27);
		ui_color(cr, UI_DANGER, 1);
		cairo_set_line_width(cr, 2);
		cairo_stroke(cr);
	}
	draw_icon(cr, n, 36, cy, ui_down(p, "popup") ? 36 : 40);
	if (picture_aside(n)) {
		draw_picture(cr, n->picture, right - 48 + 4, cy - 24, 48, 10);
		right -= 48 + 8;
	}
	struct ui_text title = {.size = 16, .weight = 600};
	const char *text = n->title[0] ? n->title : app_name(n);
	if (!n->body[0]) {
		title.lines = 2;
		ui_text_mid(cr, text, x, cy, right - x, title);
		return;
	}
	char line[sizeof(n->body)];
	flat(line, sizeof(line), n->body);
	ui_text_mid(cr, text, x, cy - 12, right - x, title);
	ui_text_mid(cr, line, x, cy + 12, right - x, POPUP_BODY);
}

static void
popup_click(struct panel *p, const char *region, double x, double y)
{
	(void)p;
	(void)region;
	(void)x;
	(void)y;
	uint32_t id = popup_id;
	struct note *n = note_find(id);
	if (n && n->transient) { // it is not in the panel
		note_opened(n, NULL);
		if (popup_id == id) { // a resident one is still there. Otherwise it may be the next one by now
			popup_end();
		}
	} else if (n) {
		notes_open(NULL);
	}
}

static void
popup_hover(struct panel *p)
{
	(void)p;
	popup_count();
}

static void
popup_shown(struct panel *p, bool on, const char *why)
{
	if (popup_id && !on && !panel_wanted(p) && strcmp(why, "asked") != 0) {
		popup_end(); // psl-spaced took it away
	} else {
		popup_count();
	}
}

static struct panel popup = {.id = "popup", .kind = "popup", .w = POPUP_W, .h = 72, .draw = popup_draw, .click = popup_click,
                             .hold = popup_click, .hover = popup_hover, .shown = popup_shown};

/*
 * The panel: layout.
 */

#define PANEL_W 424.0
#define PANEL_H 784.0
#define HEAD_H 72.0
#define FOOT_H 152.0 // from the plate to the lower edge of the close button
#define PAD 12.0
#define GAP 5.0 // between two cards
#define VIEW_MAX (PANEL_H - HEAD_H - PAD - FOOT_H)
#define EMPTY_H 140.0 // where the cards would be, when there are none
#define CARD_W (PANEL_W - 2 * PAD)
#define CARD_H 80.0 // the least, without the buttons
#define CARD_PAD 14.0 // above and below the text of a higher one
#define TEXT_X (PAD + 64)
#define TEXT_W (PANEL_W - PAD - 14 - TEXT_X)
#define SIDE 48.0 // of the picture on a card
#define BUTTON_H 48.0
#define BUTTON_GAP 8.0

static double top;             // of the plate
static double scroll, scroll0; // what is out of view above the list; the same when the drag began
static double speed;           // of the content after it has been let go, dp/s
static double moved_at, moved_dy; // the last movement of the hand
static int glide_timer;

// How long ago it has come in, with a dot before it. The spaces on both sides of the dot make it a narrow one (draw.c), so
// that it stands in the middle between the title and the time in both languages.
static void
when_text(const struct note *n, char *out, size_t size)
{
	static const char *const months[] = {"Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"};
	struct tm day = status.now, t;
	time_t now = ui_offline ? mktime(&day) : time(NULL);
	long ago = (long)difftime(now, n->when);
	localtime_r(&now, &day);
	localtime_r(&n->when, &t);
	day.tm_mday--; // the day before. Not 24 hours before: some days are longer or shorter
	day.tm_hour = 12;
	day.tm_isdst = -1;
	mktime(&day);
	if (ago < 60) {
		copy_str(out, size, T(" · now", " · 现在"));
	} else if (ago < 3600) {
		snprintf(out, size, T(" · %ld min ago", " · %ld 分钟前"), ago / 60);
	} else if (ago < 24 * 3600) {
		snprintf(out, size, T(" · %ld h ago", " · %ld 小时前"), ago / 3600);
	} else if (t.tm_year == day.tm_year && t.tm_yday == day.tm_yday) {
		copy_str(out, size, T(" · yesterday", " · 昨天"));
	} else if (ui_chinese()) {
		snprintf(out, size, " · %d月%d日", t.tm_mon + 1, t.tm_mday);
	} else {
		snprintf(out, size, " · %d %s", t.tm_mday, months[t.tm_mon % 12]);
	}
}

// The part of a card above its buttons; without cr it is only measured. Returns its height.
static double
card_text(cairo_t *cr, const struct note *n, double y0, bool down)
{
	const char *title = n->title[0] ? n->title : app_name(n);
	struct ui_text big = {.size = 16, .weight = 700}, small = {.size = 12, .weight = 400, .rgb = UI_TEXT2};
	struct ui_text body = {.size = 14, .weight = 400, .rgb = UI_TEXT2, .lines = 3};
	bool aside = picture_aside(n);
	double w = TEXT_W - (aside ? SIDE + 10 : 0);
	double title_h = ui_text_height(title, w, big), body_h = n->body[0] ? 3 + ui_text_height(n->body, w, body) : 0;
	double h = ceil(fmax(title_h + body_h + 2 * CARD_PAD, CARD_H)), y = y0 + (h - title_h - body_h) / 2;
	if (!cr) {
		return h;
	}
	draw_icon(cr, n, PAD + 12 + 20, y0 + CARD_H / 2, down ? 36 : 40);
	if (aside) {
		draw_picture(cr, n->picture, TEXT_X + TEXT_W - SIDE, y0 + (CARD_H - SIDE) / 2, SIDE, 10);
	}
	char when[32];
	when_text(n, when, sizeof(when));
	double when_w = ceil(ui_text_width(when, small)) + 1; // it is seen in any case, a long title is cut
	double title_w = ui_text_width(title, big), room = w - when_w;
	ui_text(cr, title, TEXT_X, y, fmin(ceil(title_w) + 1, room), big);
	ui_text_mid(cr, when, TEXT_X + fmin(title_w, room), y + title_h / 2 + 1, when_w, small);
	if (n->body[0]) {
		ui_text(cr, n->body, TEXT_X, y + title_h + 3, w, body);
	}
	return h;
}

static double
button_width(int in_row)
{
	return (CARD_W - 24 - (in_row - 1) * BUTTON_GAP) / in_row;
}

// So many buttons of a card stand side by side: fewer when what is written on one of them needs more room.
static int
buttons_in_row(const struct note *n)
{
	double most = 0;
	for (int i = 0; i < n->nactions; i++) {
		most = fmax(most, ui_text_width(n->actions[i].text, (struct ui_text){.size = 16, .weight = 600}) + 24);
	}
	int in_row = n->nactions == 3 ? 3 : 2;
	while (in_row > 1 && most > button_width(in_row)) {
		in_row--;
	}
	return in_row;
}

static double
card_height(struct note *n)
{
	if (!n->height) {
		int in_row = buttons_in_row(n), rows = (n->nactions + in_row - 1) / in_row;
		n->height = card_text(NULL, n, 0, false) + rows * (BUTTON_H + BUTTON_GAP) + (rows ? 4 : 0);
	}
	return n->height;
}

// What it takes up in the list.
static double
card_room(struct note *n)
{
	return n->transient ? 0 : card_height(n) + GAP;
}

static double
cards_height(void)
{
	double h = 0;
	for (int i = 0; i < nnotes; i++) {
		h += card_room(&notes[i]);
	}
	return h > 0 ? h - GAP : EMPTY_H;
}

// The plate is in the middle when the panel opens. Later on it grows and shrinks at its lower edge as far as there is
// room, so that the cards do not move away under the eye.
static void
place(bool anew)
{
	double all = cards_height(), view = fmin(all, VIEW_MAX), room = VIEW_MAX - view;
	top = anew || !panel.on ? floor(room / 2) : fmin(top, room);
	scroll = fmin(fmax(scroll, 0), all - view);
}

// Whether it begins above what is in view.
static bool
card_above(struct note *n)
{
	double y = 0;
	for (struct note *a = notes; a < n; a++) {
		y += card_room(a);
	}
	return y < scroll;
}

// Whether the user has gone down in it.
static bool
list_further(void)
{
	return scroll > 0;
}

// Something changes above what is in view: what is being read stays where it is, also while a hand pulls the list.
static void
list_moves(double by)
{
	scroll += by;
	scroll0 += by;
}

/*
 * The panel: drawing.
 */

static void
draw_buttons(struct panel *p, cairo_t *cr, const struct note *n, double y, double view_y, double view_h)
{
	int in_row = buttons_in_row(n);
	double w = button_width(in_row);
	for (int i = 0; i < n->nactions; i++) {
		char region[32];
		double by = y + (i / in_row) * (BUTTON_H + BUTTON_GAP), bx = PAD + 12 + (i % in_row) * (w + BUTTON_GAP);
		snprintf(region, sizeof(region), "act:%u:%d", n->id, i);
		if (by + BUTTON_H > view_y && by < view_y + view_h) {
			bool whole = by >= view_y && by + BUTTON_H <= view_y + view_h; // else less than 48 dp is in view, see draw_card()
			ui_text_button(p, cr, whole ? region : NULL, n->actions[i].text, bx, by, w, BUTTON_H, 0);
		}
	}
}

static void
draw_card(struct panel *p, cairo_t *cr, struct note *n, double y, double view_y, double view_h)
{
	char region[32];
	double h = card_height(n), text_h = card_text(NULL, n, 0, false);
	double y0 = fmax(y, view_y), y1 = fmin(y + text_h, view_y + view_h);
	snprintf(region, sizeof(region), "note:%u", n->id);
	if (y1 - y0 >= 48) { // of less it is not clear any more what a click means
		ui_region(p, region, UI_BUTTON, PAD, y0, CARD_W, y1 - y0);
	}
	bool hot = ui_hot(p, region); // it reaches over the whole card, see panel_hover()
	ui_box(cr, PAD, y, CARD_W, h, 24, hot ? UI_TILE_HOT : UI_TILE, hot ? 1 : 0.6);
	if (n->critical || n->fresh || n->unread) { // where the eye goes first. Unread: it is drawn before it opens
		cairo_arc(cr, PAD + 12 + 36, y + CARD_H / 2 - 15, 5, 0, 2 * M_PI);
		ui_color(cr, n->critical ? UI_DANGER : UI_RING, 1);
		cairo_fill(cr);
	}
	card_text(cr, n, y, ui_down(p, region));
	draw_buttons(p, cr, n, y + text_h, view_y, view_h);
	if (hot) {
		ui_ring(cr, PAD, y, CARD_W, h, 24);
	}
}

static void
draw_head(struct panel *p, cairo_t *cr, bool empty)
{
	struct ui_text st = {.size = 28, .weight = 700}, button = {.size = 16, .weight = 600};
	const char *title = T("Notifications", "通知中心"), *ask = T("Clear all?", "确认清空");
	double w = ui_text_width(title, st), cy = top + HEAD_H / 2, bin_x = PANEL_W - PAD - 28;
	ui_text_mid(cr, title, 24, cy, w + 2, st);
	if (settings.dnd) {
		ui_icon(cr, "moon", 24 + w + 18, cy, 20, UI_TEXT2, 1);
	}
	if (empty) { // nothing to click: no region
		ui_box(cr, bin_x - 24, cy - 24, 48, 48, 24, UI_TILE, 0.6);
		ui_icon(cr, "trash", bin_x, cy, 24, UI_TEXT, 0.45);
	} else if (asking) {
		double bw = ceil(ui_text_width(ask, button)) + 36;
		ui_text_button(p, cr, "clear", ask, bin_x + 24 - bw, cy - 24, bw, 48, 0);
	} else {
		ui_round_button(p, cr, "clear", "trash", bin_x, cy, 48, 56, 56, 0);
		ui_tip(p, "clear", T("Clear all", "清空"));
	}
}

static void
panel_draw(struct panel *p, cairo_t *cr)
{
	double all = cards_height(), view = fmin(all, VIEW_MAX), y0 = top + HEAD_H, foot = y0 + view + PAD, y = y0 - scroll;
	bool empty = true;
	ui_region(p, "plate", UI_AREA, 0, top, PANEL_W, foot - top);
	ui_plate(cr, 0, top, PANEL_W, foot - top, 32);
	if (all > view) {
		ui_region(p, "list", UI_SCROLL, 0, y0, PANEL_W, view);
		double room = view - 8, h = room * view / all; // it ends before the corner of the plate begins
		ui_box(cr, PANEL_W - 7, y0 + scroll / (all - view) * (room - h), 3, h, 1.5, UI_TEXT, 0.35);
	}
	cairo_save(cr);
	cairo_rectangle(cr, 0, y0, PANEL_W, view);
	cairo_clip(cr);
	for (int i = 0; i < nnotes; i++) {
		if (notes[i].transient) {
			continue;
		}
		double h = card_height(&notes[i]);
		if (y + h > y0 && y < y0 + view) {
			draw_card(p, cr, &notes[i], y, y0, view);
		}
		y += h + GAP;
		empty = false;
	}
	cairo_restore(cr);
	if (empty) {
		ui_text_mid(cr, T("No notifications", "暂无任何通知"), PAD, y0 + view / 2 - 8, CARD_W,
		            (struct ui_text){.size = 16, .weight = 500, .rgb = UI_TEXT2, .align = UI_CENTER});
	}
	draw_head(p, cr, empty);
	ui_home_button(p, cr, PANEL_W / 2, foot + 44);
	ui_close_button(p, cr, PANEL_W / 2, foot + 124, 56);
}

/*
 * The panel: what the user does.
 */

// The user does something else than to click the button a second time.
static void
ask_over(void)
{
	if (asking) {
		asking = false;
		panel_redraw(&panel);
	}
}

static void
clear(void)
{
	if (!asking) {
		asking = true;
		panel_redraw(&panel);
		return;
	}
	ask_over();
	for (int i = nnotes - 1; i >= 0; i--) {
		if (i < nnotes && !notes[i].transient) {
			note_close(&notes[i], DISMISSED);
		}
	}
	panel_hide(&panel);
}

static void
panel_click(struct panel *p, const char *region, double x, double y)
{
	(void)x;
	(void)y;
	unsigned id;
	int k;
	if (!strcmp(region, "clear")) {
		clear();
		return;
	}
	ask_over();
	struct note *n = sscanf(region, "note:%u", &id) == 1 ? note_find(id) : NULL;
	if (n) {
		note_opened(n, p->id);
	} else if (sscanf(region, "act:%u:%d", &id, &k) == 2 && (n = note_find(id))) {
		note_action(n, k);
	} else if (!strcmp(region, "home")) {
		shell_open("library", p->id); // the action "home" would only close this panel (05-shell.md 6.1)
	} else if (!strcmp(region, "close")) {
		panel_hide(p);
	}
}

static void
on_menu(const char *item, void *data)
{
	(void)item; // there is only one that can be chosen
	struct note *n = note_find((uint32_t)(uintptr_t)data);
	if (n) {
		note_close(n, DISMISSED);
	}
}

static bool
panel_menu(struct panel *p, const char *region, double x, double y)
{
	unsigned id;
	const struct note *n = sscanf(region, "note:%u", &id) == 1 ? note_find(id) : NULL;
	if (!n) {
		return false;
	}
	struct menu_item it[] = {{.head = true}, {.id = "delete", .icon = "trash"}};
	copy_str(it[0].text, sizeof(it[0].text), app_name(n));
	copy_str(it[1].text, sizeof(it[1].text), T("Delete notification", "删除此条通知"));
	ask_over();
	menu_open(p->id, x, y, false, it, 2, on_menu, (void *)(uintptr_t)id);
	return true;
}

#define FRAME (1.0 / 60) // seconds

// The list goes on for a while after it has been let go.
static void
glide(void *data)
{
	(void)data;
	double before = scroll;
	glide_timer = 0;
	scroll -= speed * FRAME;
	speed *= exp(-FRAME / 0.3);
	place(false);
	if (scroll != before && fabs(speed) > 30) {
		glide_timer = ui_timer(FRAME, glide, NULL);
	}
	panel_redraw_region(&panel, "list");
}

static void
panel_drag(struct panel *p, const char *region, enum ui_phase phase, double x, double y, double dx, double dy)
{
	(void)region; // only the list can be dragged; a drag may begin on one of its cards
	(void)x;
	(void)y;
	(void)dx;
	double now = ui_now(), dt = now - moved_at;
	if (phase == UI_BEGIN) {
		ask_over();
		ui_timer_stop(&glide_timer);
		scroll0 = scroll + dy;
		speed = 0;
	} else if (phase == UI_MOVE && dt > 0) {
		speed += ((dy - moved_dy) / dt - speed) * fmin(dt / 0.05, 1);
	} else if (phase == UI_END && dt < 0.1) {
		glide_timer = ui_timer(FRAME, glide, NULL);
	}
	if (phase != UI_END) {
		moved_at = now;
	}
	moved_dy = dy;
	scroll = scroll0 - dy;
	place(false);
	panel_redraw_region(p, "list");
}

// The ring goes around the whole card, its region is only the part above the buttons.
static void
panel_hover(struct panel *p)
{
	static unsigned last; // the card that was looked at before
	unsigned id = 0;
	sscanf(p->hot, "note:%u", &id);
	const struct note *n = note_find(id), *old = note_find(last);
	if ((n && n->nactions) || (old && old->nactions)) {
		panel_redraw(p);
	}
	last = id;
}

static void
panel_shown(struct panel *p, bool on, const char *why)
{
	if (!on && !strcmp(why, "room")) {
		return; // afterwards everything is as it was (8.3)
	}
	for (int i = 0; i < nnotes; i++) {
		notes[i].fresh = on && (notes[i].fresh || notes[i].unread);
		notes[i].unread = notes[i].unread && !on;
		notes[i].waits = notes[i].waits && (!on || notes[i].transient);
	}
	if (on && popup_id) {
		popup_end();
	} else if (!on) {
		ui_timer_stop(&glide_timer);
		asking = false;
		scroll = 0;
		place(true);
	}
	panel_redraw(p);
	shell_changed(CH_NOTES);
}

static struct panel panel = {.id = "notes", .kind = "notes", .w = PANEL_W, .h = PANEL_H, .draw = panel_draw, .click = panel_click,
                             .hold = panel_click, .menu = panel_menu, .drag = panel_drag, .hover = panel_hover, .shown = panel_shown};

void
notes_open(const char *from)
{
	panel_show(&panel, from);
}

/*
 * What programs send: texts.
 */

// The length of a tag that the specification allows in a body, or 0 when it is something else, "a < b" for example.
static size_t
tag_length(const char *in, bool *new_line)
{
	static const char *const names[] = {"b", "i", "u", "a", "img", "br", "p", "span", "tt", "s", "big", "small"};
	const char *name = in + 1 + (in[1] == '/');
	size_t len = 0;
	while (isalpha((unsigned char)name[len])) {
		len++;
	}
	const char *end = strchr(name, '>');
	for (size_t i = 0; len && end && i < sizeof(names) / sizeof(names[0]); i++) {
		if (strlen(names[i]) == len && !strncasecmp(names[i], name, len) && strchr(" />\n\t", name[len])) {
			*new_line = !strcmp(names[i], "br") || !strcmp(names[i], "p");
			return (size_t)(end + 1 - in);
		}
	}
	return 0;
}

// The character an entity stands for: returns its length and writes it as UTF-8. 0: it is only a "&".
static size_t
entity(const char *in, char out[7])
{
	static const struct
	{
		const char *name, *text;
	} known[] = {{"&amp;", "&"}, {"&lt;", "<"}, {"&gt;", ">"}, {"&quot;", "\""}, {"&apos;", "'"}, {"&nbsp;", " "}};
	for (size_t i = 0; i < sizeof(known) / sizeof(known[0]); i++) {
		if (!strncmp(in, known[i].name, strlen(known[i].name))) {
			strcpy(out, known[i].text);
			return strlen(known[i].name);
		}
	}
	unsigned code = 0;
	int len = 0;
	if ((sscanf(in, "&#x%6x;%n", &code, &len) == 1 || sscanf(in, "&#%7u;%n", &code, &len) == 1) && len > 0 && code >= 32 &&
	    g_unichar_validate(code)) {
		out[g_unichar_to_utf8(code, out)] = 0;
		return (size_t)len;
	}
	return 0;
}

// Plain text of a title or a label, or with lines of a body: no tags and entities then. Without control characters, empty
// lines and repeated spaces.
static void
clean(char *out, size_t size, const char *in, bool lines)
{
	char *valid = g_utf8_make_valid(in, (gssize)strnlen(in, MAX_TEXT));
	size_t n = 0;
	bool space = false, line = false; // to be put in front of the next character
	out[0] = 0;
	for (const char *p = valid; *p;) {
		char one[8] = "";
		bool new_line = false;
		size_t len = !lines ? 0 : *p == '<' ? tag_length(p, &new_line) : *p == '&' ? entity(p, one) : 0;
		if (!len) {
			gunichar c = g_utf8_get_char(p);
			bool ends = c == '\n' || c == 0x2028 || c == 0x2029, blank = ends || c == '\t';
			len = (size_t)(g_utf8_next_char(p) - p);
			new_line = ends && lines;
			if (blank || g_unichar_iscntrl(c)) {
				strcpy(one, blank ? " " : "");
			} else {
				memcpy(one, p, len);
				one[len] = 0;
			}
		}
		p += len;
		line = line || new_line;
		if (!one[0] || !strcmp(one, " ")) {
			space = space || one[0];
			continue;
		}
		const char *gap = !n ? "" : line ? LINE_BREAK : space ? " " : "";
		if (n + strlen(gap) + strlen(one) >= size) {
			break;
		}
		n = (size_t)(stpcpy(stpcpy(out + n, gap), one) - out);
		space = line = false;
	}
	g_free(valid);
}

/*
 * What programs send: pictures.
 */

static bool
is_svg(const char *path)
{
	size_t len = strlen(path);
	return len > 4 && !strcmp(path + len - 4, ".svg");
}

// A PNG or SVG file that is not too large.
static bool
file_ok(const char *path)
{
	uint8_t head[24];
	struct stat st;
	bool svg = is_svg(path);
	int fd = open(path, O_RDONLY | O_CLOEXEC | O_NONBLOCK);
	bool ok = fd >= 0 && fstat(fd, &st) == 0 && S_ISREG(st.st_mode) && st.st_size <= MAX_FILE;
	if (ok && !svg) {
		ok = read(fd, head, sizeof(head)) == (ssize_t)sizeof(head) && !memcmp(head, "\x89PNG\r\n\x1a\n", 8);
		for (int i = 16; ok && i < 24; i += 4) { // width and height
			unsigned side = (unsigned)head[i] << 24 | (unsigned)head[i + 1] << 16 | (unsigned)head[i + 2] << 8 | head[i + 3];
			ok = side > 0 && side <= MAX_SIDE;
		}
	}
	if (fd >= 0) {
		close(fd);
	}
	return ok;
}

// An icon by its name in the usual themes.
static bool
icon_by_name(const char *name, char *out, size_t size)
{
	static const char *const places[][2] = {
	    {"icons/hicolor/scalable/apps", ".svg"},
	    {"icons/hicolor/128x128/apps", ".png"},
	    {"icons/hicolor/64x64/apps", ".png"},
	    {"icons/hicolor/48x48/apps", ".png"},
	    {"icons/Adwaita/scalable/devices", ".svg"},
	    {"icons/Adwaita/scalable/places", ".svg"},
	    {"icons/Adwaita/symbolic/status", "-symbolic.svg"},
	    {"icons/Adwaita/symbolic/devices", "-symbolic.svg"},
	    {"icons/Adwaita/symbolic/legacy", "-symbolic.svg"},
	    {"icons/Adwaita/symbolic/actions", "-symbolic.svg"},
	    {"pixmaps", ".png"},
	    {"pixmaps", ".svg"},
	};
	const char *const *dirs = g_get_system_data_dirs();
	size_t len = strlen(name), symbolic = strlen("-symbolic");
	if (len > symbolic && !strcmp(name + len - symbolic, "-symbolic")) {
		len -= symbolic;
	}
	for (size_t i = 0; !strchr(name, '/') && i < sizeof(places) / sizeof(places[0]); i++) {
		for (int k = 0; dirs[k]; k++) {
			if (snprintf(out, size, "%s/%s/%.*s%s", dirs[k], places[i][0], (int)len, name, places[i][1]) < (int)size && file_ok(out)) {
				return true;
			}
		}
	}
	return false;
}

// The middle of a picture as a square of the size that is kept. Takes over in.
static cairo_surface_t *
square(cairo_surface_t *in)
{
	cairo_surface_t *s = NULL;
	int w = cairo_image_surface_get_width(in), h = cairo_image_surface_get_height(in);
	if (cairo_surface_status(in) == CAIRO_STATUS_SUCCESS && w > 0 && h > 0) {
		s = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, PICTURE, PICTURE);
		cairo_t *cr = cairo_create(s);
		double f = (double)PICTURE / (w < h ? w : h);
		cairo_translate(cr, PICTURE / 2.0, PICTURE / 2.0);
		cairo_scale(cr, f, f);
		cairo_set_source_surface(cr, in, -w / 2.0, -h / 2.0);
		cairo_pattern_set_filter(cairo_get_source(cr), CAIRO_FILTER_BEST);
		cairo_paint(cr);
		cairo_destroy(cr);
	}
	cairo_surface_destroy(in);
	return s;
}

// Pixels as in the hint image-data: rows of RGB or RGBA, not premultiplied.
static cairo_surface_t *
picture_of_pixels(int w, int h, int stride, int bits, int channels, const uint8_t *data, size_t size)
{
	if (w < 1 || h < 1 || w > MAX_SIDE || h > MAX_SIDE || bits != 8 || (channels != 3 && channels != 4) || stride < w * channels ||
	    (size_t)stride * (size_t)(h - 1) + (size_t)(w * channels) > size) {
		return NULL;
	}
	cairo_surface_t *s = cairo_image_surface_create(CAIRO_FORMAT_ARGB32, w, h);
	uint8_t *out = cairo_image_surface_get_data(s);
	for (int y = 0; out && y < h; y++) {
		const uint8_t *in = data + (size_t)y * (size_t)stride;
		uint32_t *row = (uint32_t *)(void *)(out + (size_t)y * (size_t)cairo_image_surface_get_stride(s));
		for (int x = 0; x < w; x++, in += channels) {
			uint32_t a = channels == 4 ? in[3] : 255;
			row[x] = a << 24 | (in[0] * a + 127) / 255 << 16 | (in[1] * a + 127) / 255 << 8 | (in[2] * a + 127) / 255;
		}
	}
	cairo_surface_mark_dirty(s);
	return square(s);
}

// A picture as programs name it: the address or path of a file, or the name of an icon. The first one counts. A PNG file
// is read now, it may be gone soon.
static void
picture_named(struct note *n, const char *name)
{
	char file[sizeof(n->icon)] = "";
	if (name[0] != '/' && strncmp(name, "file:", 5) != 0) {
		if (name[0] && !n->icon[0] && icon_by_name(name, file, sizeof(file))) {
			copy_str(n->icon, sizeof(n->icon), file);
		}
		return;
	}
	char *path = name[0] == '/' ? g_strdup(name) : g_filename_from_uri(name, NULL, NULL);
	if (path && strlen(path) < sizeof(file) && file_ok(path)) {
		if (is_svg(path) && !n->icon[0]) {
			copy_str(n->icon, sizeof(n->icon), path);
		} else if (!is_svg(path) && !n->picture) {
			n->picture = square(cairo_image_surface_create_from_png(path));
		}
	}
	g_free(path);
}

/*
 * The service. sd-bus answers what is malformed.
 */

#define BUS_NAME "org.freedesktop.Notifications"
#define BUS_PATH "/org/freedesktop/Notifications"
#define BUS_AGAIN_S 3.0 // until the next try to connect

static sd_bus *bus;
static int bus_fd = -1; // the one the loop watches; sd-bus does not tell it any more once it is closed
static int bus_timer;
static bool bus_busy; // sd_bus_process() runs

static void bus_open(void *data);
static void on_bus(int fd, short revents, void *data);
static void on_bus_time(void *data);

static int
read_actions(sd_bus_message *m, struct note *n)
{
	const char *key, *text;
	int r = sd_bus_message_enter_container(m, 'a', "s");
	while (r >= 0 && (r = sd_bus_message_read(m, "s", &key)) > 0 && (r = sd_bus_message_read(m, "s", &text)) > 0) {
		if (!strcmp(key, "default")) {
			n->opens = true;
		} else if (n->nactions < MAX_ACTIONS && strlen(key) < sizeof(n->actions[0].key)) {
			copy_str(n->actions[n->nactions].key, sizeof(n->actions[0].key), key);
			clean(n->actions[n->nactions].text, sizeof(n->actions[0].text), text, false);
			n->nactions += n->actions[n->nactions].text[0] != 0;
		}
	}
	return r < 0 ? r : sd_bus_message_exit_container(m);
}

// A number or truth value, of whatever type: programs are not strict about it.
static int
read_number(sd_bus_message *m, const char *type, int *out)
{
	uint8_t small;
	if (!strcmp(type, "y")) {
		int r = sd_bus_message_read(m, "v", type, &small);
		*out = r < 0 ? 0 : small;
		return r;
	}
	return strlen(type) == 1 && strchr("biu", type[0]) ? sd_bus_message_read(m, "v", type, out) : sd_bus_message_skip(m, "v");
}

static int
read_string(sd_bus_message *m, const char *type, const char **out)
{
	return !strcmp(type, "s") ? sd_bus_message_read(m, "v", type, out) : sd_bus_message_skip(m, "v");
}

static int
read_pixels(sd_bus_message *m, const char *type, cairo_surface_t **out)
{
	int w = 0, h = 0, stride = 0, alpha, bits = 0, channels = 0;
	const void *data = NULL;
	size_t size = 0;
	if (strcmp(type, "(iiibiiay)") != 0) {
		return sd_bus_message_skip(m, "v");
	}
	int r = sd_bus_message_enter_container(m, 'v', type);
	r = r < 0 ? r : sd_bus_message_enter_container(m, 'r', "iiibiiay");
	r = r < 0 ? r : sd_bus_message_read(m, "iiibii", &w, &h, &stride, &alpha, &bits, &channels);
	r = r < 0 ? r : sd_bus_message_read_array(m, 'y', &data, &size);
	r = r < 0 ? r : sd_bus_message_exit_container(m);
	r = r < 0 ? r : sd_bus_message_exit_container(m);
	cairo_surface_t *s = r < 0 ? NULL : picture_of_pixels(w, h, stride, bits, channels, data, size);
	if (s) {
		if (*out) {
			cairo_surface_destroy(*out);
		}
		*out = s;
	}
	return r;
}

struct hints
{
	int urgency, transient, resident;
	const char *entry, *path; // valid as long as the message
};

static int
read_hints(sd_bus_message *m, struct note *n, struct hints *h)
{
	const char *key, *type;
	int r = sd_bus_message_enter_container(m, 'a', "{sv}");
	while (r >= 0 && (r = sd_bus_message_enter_container(m, 'e', "sv")) > 0) {
		r = sd_bus_message_read(m, "s", &key);
		r = r < 0 ? r : sd_bus_message_peek_type(m, NULL, &type);
		if (r < 0) {
			return r;
		}
		if (!strcmp(key, "urgency")) {
			r = read_number(m, type, &h->urgency);
		} else if (!strcmp(key, "transient")) {
			r = read_number(m, type, &h->transient);
		} else if (!strcmp(key, "resident")) {
			r = read_number(m, type, &h->resident);
		} else if (!strcmp(key, "desktop-entry")) {
			r = read_string(m, type, &h->entry);
		} else if (!strcmp(key, "image-path") || !strcmp(key, "image_path")) {
			r = read_string(m, type, &h->path);
		} else if (!strcmp(key, "image-data") || !strcmp(key, "image_data") || (!strcmp(key, "icon_data") && !n->picture)) {
			r = read_pixels(m, type, &n->picture);
		} else {
			r = sd_bus_message_skip(m, "v");
		}
		r = r < 0 ? r : sd_bus_message_exit_container(m);
	}
	return r < 0 ? r : sd_bus_message_exit_container(m);
}

static int
on_notify(sd_bus_message *m, void *data, sd_bus_error *error)
{
	(void)data;
	(void)error;
	const char *app, *icon, *title, *body;
	uint32_t replaces;
	int32_t timeout = -1;
	struct hints h = {.urgency = 1, .entry = "", .path = ""};
	struct note n = {.unread = !panel.on, .fresh = panel.on, .when = time(NULL)};
	int r = sd_bus_message_read(m, "susss", &app, &replaces, &icon, &title, &body);
	r = r < 0 ? r : read_actions(m, &n);
	r = r < 0 ? r : read_hints(m, &n, &h);
	r = r < 0 ? r : sd_bus_message_read(m, "i", &timeout);
	if (r < 0) {
		if (n.picture) {
			cairo_surface_destroy(n.picture);
		}
		return r;
	}
	clean(n.app, sizeof(n.app), app, false);
	clean(n.title, sizeof(n.title), title, false);
	clean(n.body, sizeof(n.body), body, true);
	size_t len = strlen(h.entry), ending = strlen(".desktop");
	copy_str(n.entry, sizeof(n.entry), h.entry);
	if (len < sizeof(n.entry) && len > ending && !strcmp(n.entry + len - ending, ".desktop")) {
		n.entry[len - ending] = 0;
	}
	const struct app *a = app_by(n.entry, app);
	copy_str(n.entry, sizeof(n.entry), a ? a->id : "");
	picture_named(&n, h.path);
	picture_named(&n, icon);
	n.critical = h.urgency == 2;
	n.transient = h.transient != 0;
	n.resident = h.resident != 0;
	n.expires = timeout > 0 ? ui_now() + fmax(timeout / 1000.0, POPUP_MIN_S) : 0;
	uint32_t id = note_put(&n, replaces);
	r = sd_bus_reply_method_return(m, "u", id);
	popup_begin(id);
	return r;
}

static int
on_close(sd_bus_message *m, void *data, sd_bus_error *error)
{
	(void)data;
	uint32_t id;
	int r = sd_bus_message_read(m, "u", &id);
	if (r < 0) {
		return r;
	}
	struct note *n = note_find(id);
	if (!n) {
		return sd_bus_error_setf(error, SD_BUS_ERROR_INVALID_ARGS, "There is no notification %u", id);
	}
	note_close(n, RECALLED);
	return sd_bus_reply_method_return(m, "");
}

static int
on_capabilities(sd_bus_message *m, void *data, sd_bus_error *error)
{
	(void)data;
	(void)error;
	return sd_bus_reply_method_return(m, "as", 4, "actions", "body", "icon-static", "persistence");
}

static int
on_information(sd_bus_message *m, void *data, sd_bus_error *error)
{
	(void)data;
	(void)error;
	return sd_bus_reply_method_return(m, "ssss", "psl-shell", "PICO Space Linux", "1", "1.2");
}

static const sd_bus_vtable service[] = {
    SD_BUS_VTABLE_START(0),
    SD_BUS_METHOD("Notify", "susssasa{sv}i", "u", on_notify, SD_BUS_VTABLE_UNPRIVILEGED),
    SD_BUS_METHOD("CloseNotification", "u", "", on_close, SD_BUS_VTABLE_UNPRIVILEGED),
    SD_BUS_METHOD("GetCapabilities", "", "as", on_capabilities, SD_BUS_VTABLE_UNPRIVILEGED),
    SD_BUS_METHOD("GetServerInformation", "", "ssss", on_information, SD_BUS_VTABLE_UNPRIVILEGED),
    SD_BUS_SIGNAL("NotificationClosed", "uu", 0),
    SD_BUS_SIGNAL("ActionInvoked", "us", 0),
    SD_BUS_VTABLE_END,
};

static int
on_name(sd_bus_message *m, void *data, sd_bus_error *error)
{
	(void)data;
	(void)error;
	uint32_t answer = 0;
	const sd_bus_error *e = sd_bus_message_get_error(m);
	if (e) {
		fprintf(stderr, "psl-shell: notifications: %s\n", e->message);
	} else if (sd_bus_message_read(m, "u", &answer) > 0 && answer != 1 && answer != 4) {
		fprintf(stderr, "psl-shell: another program shows the notifications; they come here when it ends\n");
	}
	return 0;
}

static void
bus_watch(int fd, int events)
{
	if (fd != bus_fd && bus_fd >= 0) {
		ui_unwatch(bus_fd);
	}
	if (fd >= 0) {
		ui_watch(fd, (short)events, on_bus, NULL);
	}
	bus_fd = fd;
}

static void
bus_lost(void)
{
	fprintf(stderr, "psl-shell: the session bus has gone away\n");
	bus_watch(-1, 0);
	ui_timer_stop(&bus_timer);
	bus = sd_bus_close_unref(bus);
	bus_timer = ui_timer(BUS_AGAIN_S, bus_open, NULL);
	// The programs that have sent them are gone as well.
	for (int i = 0; i < nnotes; i++) {
		notes[i].expires = notes[i].height = 0;
		notes[i].nactions = 0;
		notes[i].opens = false;
	}
	list_changed();
}

// Has the loop call when sd-bus wants to read, write or look at the time again.
static void
bus_wait(void)
{
	uint64_t until = UINT64_MAX; // µs, the clock of ui_now()
	int fd = sd_bus_get_fd(bus), events = sd_bus_get_events(bus);
	if (fd < 0 || events < 0 || sd_bus_get_timeout(bus, &until) < 0) {
		bus_lost();
		return;
	}
	bus_watch(fd, events);
	ui_timer_stop(&bus_timer);
	if (until != UINT64_MAX) {
		bus_timer = ui_timer(fmax((double)until / 1e6 - ui_now(), 0), on_bus_time, NULL);
	}
}

static void
bus_work(void)
{
	int r = 1;
	bus_busy = true;
	for (int i = 0; i < 50 && r > 0; i++) { // the panels want their turn, too
		r = sd_bus_process(bus, NULL);
	}
	bus_busy = false;
	if (r < 0) {
		bus_lost();
	} else {
		bus_wait();
	}
}

static void
on_bus(int fd, short revents, void *data)
{
	(void)fd;
	(void)revents;
	(void)data;
	bus_work();
}

static void
on_bus_time(void *data)
{
	(void)data;
	bus_timer = 0;
	bus_work();
}

// These only send. What has come in waits for the loop: it could change the list while somebody goes through it.
static void
bus_say_closed(uint32_t id, enum closed why)
{
	if (bus) {
		sd_bus_emit_signal(bus, BUS_PATH, BUS_NAME, "NotificationClosed", "uu", id, (uint32_t)why);
	}
	if (bus && !bus_busy) {
		bus_wait();
	}
}

static void
bus_say_action(uint32_t id, const char *key)
{
	if (bus) {
		sd_bus_emit_signal(bus, BUS_PATH, BUS_NAME, "ActionInvoked", "us", id, key);
	}
	if (bus && !bus_busy) {
		bus_wait();
	}
}

static void
bus_open(void *data)
{
	(void)data;
	static bool said;
	bus_timer = 0;
	int r = sd_bus_open_user(&bus);
	r = r < 0 ? r : sd_bus_add_object_vtable(bus, NULL, BUS_PATH, BUS_NAME, service, NULL);
	r = r < 0 ? r : sd_bus_request_name_async(bus, NULL, BUS_NAME, SD_BUS_NAME_REPLACE_EXISTING | SD_BUS_NAME_QUEUE, on_name, NULL);
	if (r >= 0) {
		said = false;
		bus_work();
		return;
	}
	if (!said) {
		fprintf(stderr, "psl-shell: no notifications without a session bus: %s\n", strerror(-r));
		said = true;
	}
	bus = sd_bus_close_unref(bus);
	bus_timer = ui_timer(BUS_AGAIN_S, bus_open, NULL);
}

/*
 * The part.
 */

static void
start(void)
{
	place(true);
	panel_add(&panel);
	panel_add(&popup);
	bus_open(NULL);
}

static void
changed(unsigned what)
{
	static int minute; // of the year: the headset may have slept for some hours to the very minute
	const int now = (status.now.tm_yday * 24 + status.now.tm_hour) * 60 + status.now.tm_min;
	if ((what & CH_STATUS) && now != minute) {
		minute = now;
		if (nnotes) { // how long ago everything was; also while it is closed, it comes up as it was drawn last
			panel_redraw(&panel);
		}
	}
	if (what & (CH_APPS | CH_SETTINGS)) {
		for (int i = 0; i < nnotes; i++) {
			notes[i].height = 0; // the language may have changed
		}
		place(false);
		panel_redraw(&panel);
		panel_redraw(&popup);
	}
	const struct note *n = note_find(popup_id);
	const struct win *w = n ? win_find(n->win) : NULL;
	bool settled = n && n->win[0] && (!w || win_here(w)); // it is gone, or the user is there
	if ((settings.dnd && n && !n->critical) || settled) {
		popup_end();
	}
}

// notify <text>: the shell itself has something to say.
static bool
command(int argc, char **argv)
{
	if (argc < 2 || strcmp(argv[0], "notify") != 0) {
		return false;
	}
	struct note n = {.unread = !panel.on, .fresh = panel.on, .when = time(NULL)};
	char text[1024] = "";
	for (int i = 1; i < argc; i++) {
		size_t len = strlen(text);
		snprintf(text + len, sizeof(text) - len, "%s%s", i > 1 ? " " : "", argv[i]);
	}
	copy_str(n.app, sizeof(n.app), "PICO Space Linux");
	clean(n.title, sizeof(n.title), text, false);
	popup_begin(note_put(&n, 0));
	return true;
}

/*
 * Pictures.
 */

static struct note *
sample(const char *app, const char *title, const char *body, bool unread, const char *act1, const char *act2, const char *act3)
{
	static const long ago[] = {4 * 24 * 60, 25 * 60, 3 * 60, 4, 23 * 60, 59, 0}; // minutes, of the oldest one first
	struct note n = {.unread = unread, .fresh = unread};
	struct tm now = status.now;
	const char *const texts[] = {act1, act2, act3};
	const struct app *a = app_by(app, app);
	n.when = mktime(&now) - 60 * ago[nnotes];
	copy_str(n.app, sizeof(n.app), app);
	copy_str(n.entry, sizeof(n.entry), a ? a->id : "");
	clean(n.title, sizeof(n.title), title, false);
	clean(n.body, sizeof(n.body), body, true);
	for (int i = 0; i < 3 && texts[i]; i++) {
		copy_str(n.actions[n.nactions++].text, sizeof(n.actions[0].text), texts[i]);
	}
	note_put(&n, 0);
	return &notes[0];
}

static cairo_surface_t *
sample_picture(void)
{
	static uint8_t px[64 * 48 * 3];
	for (int i = 0; i < 64 * 48; i++) {
		px[3 * i] = (uint8_t)(90 + 2 * (i % 64));
		px[3 * i + 1] = (uint8_t)(60 + 3 * (i / 64));
		px[3 * i + 2] = (uint8_t)(200 - 2 * (i % 64));
	}
	return picture_of_pixels(64, 48, 64 * 3, 8, 3, px, sizeof(px));
}

static void
popup_shot(const struct note *n, const char *dir, const char *suffix, const char *hot)
{
	popup_id = n->id;
	popup.h = n->body[0] ? 88 : 72;
	ui_shot(&popup, dir, suffix, hot, NULL);
	popup_id = 0;
}

static void
shots(const char *dir)
{
	struct status before = status;
	mktime(&status.now); // also the day of the year
	place(true);
	ui_shot(&panel, dir, "-empty", NULL, NULL);

	sample("backup", "The backup is complete", "", false, NULL, NULL, NULL);
	sample("calendar", "Dentist", "Tomorrow at 9:30 &amp; bring the <b>insurance card</b>", false, "Snooze", "Open", NULL);
	sample("files", "42 files copied", "From Downloads to Documents", false, NULL, NULL, NULL);
	struct note *n = sample("mail", "Ada Lovelace", "Notes on the engine\nHere are the pages we talked about.", true, "Reply",
	                        "Mark as read", NULL);
	n->picture = sample_picture();
	place(true);
	popup_shot(n, dir, "", NULL);
	popup_shot(n, dir, "-hot", "popup");
	popup_shot(&notes[3], dir, "-title", NULL);
	const struct win *w = &wins[3]; // in another space
	for (int i = 0; i < 3; i++) {
		copy_str(space_find(w->space)->name, sizeof(spaces[0].name), i < 2 ? "" : "一二三四五六七八九十一二三四五六七八九十一二三四");
		notes_elsewhere(w, i != 1);
		popup_shot(&notes[0], dir, (const char *const[]){"-asks", "-new", "-asks-long"}[i], NULL);
		note_remove(&notes[0]);
	}
	space_find(w->space)->name[0] = 0;
	ui_shot(&panel, dir, "", NULL, NULL);
	char region[32];
	snprintf(region, sizeof(region), "note:%u", notes[1].id);
	ui_shot(&panel, dir, "-hot", region, NULL);
	panel_menu(&panel, region, 0, 0);
	ui_shot(panel_find("menu"), dir, "-notes", "item:1", NULL);
	menu_close();
	snprintf(region, sizeof(region), "act:%u:1", notes[0].id);
	asking = true;
	ui_shot(&panel, dir, "-asking", region, NULL);
	asking = false;

	n = sample("A program with a very long name that nobody will ever read",
	           "A title that is much too long for one line and also for two lines, whatever is done about it",
	           "The body is long as well. It goes on and on, because its program has a lot to say and does not know when to stop. "
	           "At some point nobody reads it any more.\nAnother line", true, "Yes", "No", "Later");
	n->critical = true;
	n->picture = sample_picture();
	sample("photos", "", "Only a body", true, "One action", NULL, NULL);
	sample("music", "Three long answers", "", true, "Play the album", "Add it to the list", "Never ask again");
	settings.dnd = true;
	place(true);
	ui_shot(&panel, dir, "-long", NULL, NULL);
	popup_shot(&notes[2], dir, "-long", NULL);
	scroll = 190;
	place(false);
	ui_shot(&panel, dir, "-long-scrolled", "list", NULL);
	settings.dnd = false;
	scroll = 0;
	while (nnotes > 2) { // these are the unread ones in the pictures of other panels
		note_remove(&notes[0]);
	}
	notes[0].unread = notes[1].unread = true;
	status = before;
}

const struct part part_notes = {.name = "notes", .start = start, .changed = changed, .command = command, .shots = shots};
