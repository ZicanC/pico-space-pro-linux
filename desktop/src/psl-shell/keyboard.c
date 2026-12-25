// SPDX-License-Identifier: BSL-1.0
/*
 * keyboard.c - the keyboard on the screen (desktop/docs/05-shell.md 3.8, 9.7, 9.8): its keys, the words above them, and when
 * it comes and goes by itself. Where the strokes go is in typing.c.
 */
#define _GNU_SOURCE
#include "typing.h"

#include "../shell-proto/shell_proto.h"

#include <glib.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static struct panel kbd;

/*
 * The keys. A row is 720 dp wide. What can be hit reaches from key to key and to the edges of the plate, so that no
 * glance is lost between two keys; the keys that are drawn are GAP smaller.
 */

#define WIDTH 744.0
#define HEIGHT 464.0
#define STRIP 64.0 // above the keys: the words. Nothing is there when letters are not pinyin
#define PAD 12.0
#define ROW 64.0
#define ROWS 5
#define GAP 8.0
#define BAR 408.0 // the bar with the handle begins here; the last row of keys can be hit down to it
#define TEXT_X 80.0 // in the bar: what has been typed
#define TEXT_W 180.0

enum layer
{
	LETTERS,
	SIGNS,
	DIGITS,
	WORDS, // more of them than in the strip
	LAYERS,
};

enum deed
{
	SPACER, // not a key
	TYPE,
	SHIFT,
	CTRL,
	SWITCH, // to another layer
	LANGUAGE,
	TURN, // to other words
};

struct key
{
	enum deed deed;
	double w;
	const char *name;        // its region is key:<name>; NULL: as xkbcommon calls sym
	const char *text, *icon; // on the key; neither: the character
	xkb_keysym_t sym, upper; // upper: with shift, or 0
	bool repeats;            // while it is held
	enum layer to;
	int by;                  // -1, 1: back or forth
};

#define CHAR(c, up) {.deed = TYPE, .w = 66, .sym = c, .upper = up}
#define LETTER(c) CHAR(c, c - 32)
#define SIGN(c) CHAR(c, 0)
#define WIDE(c) {.deed = TYPE, .w = 132, .sym = c}
#define WORD(n, t, s, width) {.deed = TYPE, .w = width, .name = n, .text = t, .sym = s}
#define ARROW(n, s) {.deed = TYPE, .w = 66, .name = n, .icon = "arrow-" n, .sym = s, .repeats = true}
#define TO(n, t, layer_, width) {.deed = SWITCH, .w = width, .name = n, .text = t, .to = layer_}
#define ESC WORD("esc", "esc", XKB_KEY_Escape, 60)
#define TAB WORD("tab", "tab", XKB_KEY_Tab, 60)
#define CONTROL(width) {.deed = CTRL, .w = width, .name = "ctrl", .text = "ctrl"}
#define LEFT ARROW("left", XKB_KEY_Left)
#define RIGHT ARROW("right", XKB_KEY_Right)
#define UP ARROW("up", XKB_KEY_Up)
#define DOWN ARROW("down", XKB_KEY_Down)
#define ZH_EN {.deed = LANGUAGE, .w = 66, .name = "language"}
#define SPACE {.deed = TYPE, .w = 165, .name = "space", .icon = "space", .sym = ' '}
#define ENTER {.deed = TYPE, .w = 132, .name = "enter", .icon = "enter", .sym = XKB_KEY_Return}
#define BACKSPACE \
	{.deed = TYPE, .w = 132, .name = "backspace", .icon = "backspace", .sym = XKB_KEY_BackSpace, .repeats = true}
// The last row, the same everywhere but for its first key
#define LAST_ROW(first) first, ZH_EN, LEFT, RIGHT, SIGN(','), SPACE, SIGN('.'), ENTER

static const struct key letters[] = {
	ESC, CHAR('1', '!'), CHAR('2', '@'), CHAR('3', '#'), CHAR('4', '$'), CHAR('5', '%'), CHAR('6', '^'), CHAR('7', '&'),
	CHAR('8', '*'), CHAR('9', '('), CHAR('0', ')'),
	TAB, LETTER('q'), LETTER('w'), LETTER('e'), LETTER('r'), LETTER('t'), LETTER('y'), LETTER('u'), LETTER('i'),
	LETTER('o'), LETTER('p'),
	CONTROL(93), LETTER('a'), LETTER('s'), LETTER('d'), LETTER('f'), LETTER('g'), LETTER('h'), LETTER('j'), LETTER('k'),
	LETTER('l'), {.deed = SPACER, .w = 33},
	{.deed = SHIFT, .w = 126, .name = "shift"}, LETTER('z'), LETTER('x'), LETTER('c'), LETTER('v'), LETTER('b'),
	LETTER('n'), LETTER('m'), BACKSPACE,
	LAST_ROW(TO("signs", "#+=", SIGNS, 93)),
};

// Every sign of ASCII but the two of the last row, the most frequent ones in the middle, and the keys a terminal needs.
static const struct key signs[] = {
	ESC, SIGN('!'), SIGN('@'), SIGN('#'), SIGN('$'), SIGN('%'), SIGN('^'), SIGN('&'), SIGN('*'), SIGN('('), SIGN(')'),
	TAB, SIGN('~'), SIGN('`'), SIGN('_'), SIGN('-'), SIGN('/'), SIGN(':'), SIGN(';'), SIGN('\''), SIGN('"'), SIGN('?'),
	CONTROL(60), SIGN('['), SIGN(']'), SIGN('{'), SIGN('}'), SIGN('='), SIGN('+'), SIGN('<'), SIGN('>'), SIGN('\\'),
	SIGN('|'),
	TO("digits", "123", DIGITS, 126), UP, DOWN,
	WORD("home", "home", XKB_KEY_Home, 66), WORD("end", "end", XKB_KEY_End, 66),
	WORD("page-up", "pg up", XKB_KEY_Page_Up, 66), WORD("page-down", "pg dn", XKB_KEY_Page_Down, 66),
	WORD("delete", "del", XKB_KEY_Delete, 66), BACKSPACE,
	LAST_ROW(TO("letters", "abc", LETTERS, 93)),
};

static const struct key digits[] = {
	ESC, SIGN('+'), SIGN('-'), WIDE('1'), WIDE('2'), WIDE('3'), SIGN('/'), SIGN(':'),
	TAB, SIGN('('), SIGN(')'), WIDE('4'), WIDE('5'), WIDE('6'), SIGN('='), SIGN('%'),
	CONTROL(60), SIGN('$'), SIGN('^'), WIDE('7'), WIDE('8'), WIDE('9'), UP, DOWN,
	TO("signs", "#+=", SIGNS, 192), WIDE('*'), WIDE('0'), WIDE('#'), BACKSPACE,
	LAST_ROW(TO("letters", "abc", LETTERS, 93)),
};

#define LIST_W 588.0 // the words are left of these keys
static const struct key words[] = {
	{.deed = SPACER, .w = LIST_W}, {.deed = TURN, .w = 132, .name = "words-back", .icon = "chevron-left", .by = -1},
	{.deed = SPACER, .w = LIST_W}, {.deed = TURN, .w = 132, .name = "words-on", .icon = "chevron-right", .by = 1},
	{.deed = SPACER, .w = 720},
	{.deed = SPACER, .w = LIST_W}, BACKSPACE,
	LAST_ROW(TO("letters", "abc", LETTERS, 93)),
};

static struct place // of a key in its layer
{
	const struct key *key;
	char region[32];
	double x, y, w;        // of the key that is drawn
	double hx, hy, hw, hh; // what can be hit
} places[LAYERS][56];
static int nplaces[LAYERS];

static void
lay_out(enum layer layer, const struct key *keys, int n)
{
	double x = PAD, spare = 0;
	int row = 0;
	struct place *pl = NULL; // the last key of this row
	nplaces[layer] = 0;
	for (int i = 0; i < n; i++) {
		const struct key *k = &keys[i];
		if (k->deed == LANGUAGE && !pinyin_there()) {
			spare = k->w; // the space bar gets it
			continue;
		}
		double w = k->w + (k->sym == ' ' ? spare : 0);
		if (k->deed != SPACER) {
			char name[24];
			if (!k->name) {
				xkb_keysym_get_name(k->sym, name, sizeof(name));
			}
			pl = &places[layer][nplaces[layer]++];
			pl->key = k;
			snprintf(pl->region, sizeof(pl->region), "key:%s", k->name ? k->name : name);
			pl->x = x + GAP / 2;
			pl->y = STRIP + PAD + row * ROW + GAP / 2;
			pl->w = w - GAP;
			pl->hx = x > PAD ? x : 0;
			pl->hy = STRIP + (row > 0 ? PAD + row * ROW : 0);
			pl->hh = (row < ROWS - 1 ? STRIP + PAD + (row + 1) * ROW : BAR) - pl->hy;
		}
		x += w;
		bool last = x > WIDTH - PAD - 1;
		if (pl) {
			pl->hw = (last ? WIDTH : x) - pl->hx;
		}
		if (last) {
			x = PAD;
			pl = NULL;
			row++;
		}
	}
}

static void
lay_out_all(void)
{
	lay_out(LETTERS, letters, G_N_ELEMENTS(letters));
	lay_out(SIGNS, signs, G_N_ELEMENTS(signs));
	lay_out(DIGITS, digits, G_N_ELEMENTS(digits));
	lay_out(WORDS, words, G_N_ELEMENTS(words));
}

static enum layer layer;
static bool sign_typed; // since this layer was shown
static enum { SHIFT_OFF, SHIFT_ONCE, SHIFT_LOCKED } shift;
static double shift_at; // when it was pressed
static bool ctrl;       // for the next key
static int nspots, nstrip; // words that can be taken: all, and those in the strip, which come first

static const struct place *
place_find(const char *region)
{
	for (int i = 0; i < nplaces[layer]; i++) {
		if (!strcmp(places[layer][i].region, region)) {
			return &places[layer][i];
		}
	}
	return NULL;
}

static void
show_layer(enum layer to)
{
	layer = to;
	nspots = nstrip;
	sign_typed = false;
	if (shift == SHIFT_ONCE) {
		shift = SHIFT_OFF;
	}
	panel_redraw(&kbd);
}

// What the key types now. As on any other keyboard shift changes the digits too, caps lock only the letters, and those
// only as text: with ctrl it makes no difference.
static xkb_keysym_t
key_sym(const struct key *k)
{
	bool letter = k->sym >= 'a' && k->sym <= 'z';
	return k->upper && (shift == SHIFT_ONCE || (shift == SHIFT_LOCKED && letter && !ctrl)) ? k->upper : k->sym;
}

// What psl-pinyin makes of a key that is no letter (9.10), or NULL. Quotes come in turns: their keys show both.
static const char *
chinese_mark(const struct key *k)
{
	static const struct
	{
		xkb_keysym_t sym;
		const char *text;
	} marks[] = {{',', "，"}, {'.', "。"}, {'?', "？"}, {'!', "！"},  {':', "："}, {';', "；"},  {'(', "（"},
	             {')', "）"}, {'<', "《"}, {'>', "》"}, {'[', "【"},  {']', "】"}, {'\\', "、"}, {'"', "“”"},
	             {'\'', "‘’"}, {'^', "…"}, {'_', "—"}, {'$', "￥"}, {'`', "·"}};
	for (size_t i = 0; i < G_N_ELEMENTS(marks) && k->deed == TYPE && !ctrl && typing_chinese(); i++) {
		if (marks[i].sym == key_sym(k)) {
			return marks[i].text;
		}
	}
	return NULL;
}

/*
 * The words: the first ones in the strip above the keys, more of them in the place of the letters.
 */

#define CELL 84.0 // of the list, where a long word takes several
#define COLUMNS 7
#define CELLS (COLUMNS * (ROWS - 1))
#define MORE_X (WIDTH - PAD - 64) // the arrow at the end of the strip

static const struct ui_text word_style = {.size = 26, .align = UI_CENTER};
static struct spot // a word that can be taken
{
	char region[32];
	int word; // its number
	const char *text;
	double x, y, w, h; // what can be hit
} spots[16 + CELLS];
static int starts[100], page; // of the list: the first word of every page so far, and the one that is shown

static void
add_spot(int word, const char *text, double x, double y, double w, double h)
{
	struct spot *s = &spots[nspots++];
	*s = (struct spot){.word = word, .text = text, .x = x, .y = y, .w = w, .h = h};
	snprintf(s->region, sizeof(s->region), "key:word-%d", word);
}

static const struct spot *
spot_find(const char *region)
{
	for (int i = 0; i < nspots; i++) {
		if (!strcmp(spots[i].region, region)) {
			return &spots[i];
		}
	}
	return NULL;
}

static void
fill_strip(void)
{
	double x = PAD;
	nspots = 0;
	for (int i = 0; i < typing_words.n; i++) {
		double w = fmin(fmax(ceil(ui_text_width(typing_words.word[i], word_style)) + 28, 64), MORE_X - PAD);
		if (x + w > MORE_X) {
			break;
		}
		add_spot(i, typing_words.word[i], x, 0, w, STRIP);
		x += w;
	}
	nstrip = nspots;
}

static void
fill_list(void)
{
	int cell = 0;
	nspots = nstrip;
	for (int i = 0; i < typing_more.n; i++) {
		int wide = MIN((int)ceil((ui_text_width(typing_more.word[i], word_style) + 20) / CELL), COLUMNS);
		if (cell % COLUMNS + wide > COLUMNS) {
			cell += COLUMNS - cell % COLUMNS; // the next row
		}
		if (cell + wide > CELLS) {
			break;
		}
		add_spot(typing_more.from + i, typing_more.word[i], PAD + cell % COLUMNS * CELL, STRIP + PAD + cell / COLUMNS * ROW,
		         wide * CELL, ROW);
		cell += wide;
	}
}

// Number of the first word behind those that are shown, or 0.
static int
next_word(void)
{
	const struct pinyin *p = nspots > nstrip ? &typing_more : &typing_words;
	return nspots && (nspots - (p == &typing_more ? nstrip : 0) < p->n || p->more) ? spots[nspots - 1].word + 1 : 0;
}

static bool
can_turn(int by)
{
	return by < 0 ? page > 0 : next_word() && page + 1 < (int)G_N_ELEMENTS(starts);
}

// The next page of the list, or the one before; 0: the first one. keyboard_further() follows.
static void
turn_list(int by)
{
	if (by == 0) {
		page = 0;
		starts[0] = nstrip;
	} else if (!can_turn(by)) {
		return;
	} else if (by > 0) {
		starts[page + 1] = next_word();
	}
	page += by;
	typing_page(starts[page], CELLS);
}

void
keyboard_words(void)
{
	fill_strip();
	if (layer == WORDS && next_word() && !typing_by_real()) {
		turn_list(0); // until they are here the old ones stay in the picture
	} else if (layer == WORDS) {
		show_layer(LETTERS);
	} else {
		panel_redraw_region(&kbd, "words");
		panel_redraw_region(&kbd, "text");
	}
}

void
keyboard_further(void)
{
	if (layer == WORDS && typing_more.from == starts[page]) {
		fill_list();
		panel_redraw(&kbd);
	}
}

void
keyboard_language(void)
{
	lay_out_all(); // with the key for it, or without
	panel_redraw(&kbd);
	if (keyboard_on() && typing_chinese()) {
		pinyin_start();
	}
}

/*
 * It comes and goes.
 */

#define NEXT_FIELD 0.15 // s: it waits so long for another field

static bool by_itself; // it came up because a field was entered, or clicked
static bool called;    // the user wanted it for a field of the shell itself, and it goes with that field
static bool put_away;  // the user has closed it in the field of an application that is or was the last one, or a panel has
static bool by_panel;  // it was a panel
static bool by_pinch;  // neither: it has not come, because it was a pinch that gave the window the focus (typing.c)
static long away_con;  // there: typing_con
static struct          // the last field that was left
{
	struct field field;
	char win[32];
	double at;
} left;

#define CLOSING 1.0 // s
static struct // the window that is about to close: it has lost the keyboard for a moment (win_close()), and enters the same field once more
{
	char win[32];
	double at;
} closing;

static int leave_timer, alike_timer;

static void
fit_layer(void)
{
	switch (typing_for_own() ? PURPOSE_NORMAL : typing_field.purpose) {
	case PURPOSE_DIGITS:
	case PURPOSE_NUMBER:
	case PURPOSE_PHONE:
	case PURPOSE_PIN:
	case PURPOSE_DATE:
	case PURPOSE_TIME:
	case PURPOSE_DATETIME: show_layer(DIGITS); break;
	default: show_layer(LETTERS); break;
	}
}

// The control centre shows whether it is there.
static void
tell_control(void)
{
	struct panel *p = panel_find("control");
	if (p) {
		panel_redraw_region(p, "keyboard");
	}
}

static void call_over(void);

static void
come_up(void)
{
	shift = SHIFT_OFF;
	ctrl = false;
	call_over();
	fit_layer();
	panel_show(&kbd, NULL);
	tell_control();
	bars_keyboard();
	if (typing_chinese()) {
		pinyin_start();
	}
}

// It fades out when the user puts it away. When its field is gone it is simply not there any more (9.8).
static void
go_away(bool fades)
{
	by_itself = called = false;
	ui_timer_stop(&leave_timer);
	if (fades) {
		panel_hide(&kbd);
	} else {
		panel_hide_now(&kbd);
	}
	tell_control();
	if (!typing_by_real() || !status.has_keyboard) {
		typing_drop();
	}
	typing_look();
	lessons_keyboard_gone();
}

bool
keyboard_on(void)
{
	return panel_wanted(&kbd);
}

// While the shell has a field of its own that says nothing about the one of the application behind it.
static void
note_put_away(bool yes)
{
	if (!typing_for_own()) {
		put_away = yes;
		by_pinch = false;
		away_con = typing_con;
	}
	by_panel = false;
}

void
keyboard_toggle(void)
{
	bool on = keyboard_on();
	note_put_away(on && typing_window[0]);
	if (on) {
		go_away(true);
	} else {
		come_up();
	}
}

static void
shown(struct panel *p, bool on, const char *why)
{
	// psl-spaced has closed it by itself, for a panel that has been opened (3.4). It does not come back by itself then.
	if (!on && !panel_wanted(p) && strcmp(why, "asked") != 0) {
		note_put_away(typing_window[0]);
		by_panel = put_away && !strcmp(why, "replaced");
		go_away(false);
	}
}

static void
leave(void *data)
{
	(void)data;
	go_away(false);
}

bool
keyboard_comes(void)
{
	return strcmp(settings.keyboard, "asked") != 0 && !status.has_keyboard;
}

void
keyboard_own(bool on)
{
	ui_timer_stop(&leave_timer);
	if (on && keyboard_on()) {
		fit_layer();
	} else if (on && !(status.has_keyboard && typing_taken())) {
		by_itself = true;
		come_up();
	} else if (!on && (by_itself || called) && keyboard_comes()) {
		// The field of an application may follow at once.
		by_itself = true;
		leave_timer = ui_timer(NEXT_FIELD, leave, NULL);
	} else if (!on && (by_itself || called)) {
		go_away(false);
	}
	panel_redraw(&kbd); // its lowest strip is another one then
}

void
keyboard_call(void)
{
	if (!keyboard_on()) {
		called = true;
		come_up();
	}
}

void
keyboard_put_away(void)
{
	if (keyboard_on()) {
		go_away(true);
	}
}

void
keyboard_dismiss(void)
{
	const struct win *w = win_focused();
	if ((!put_away || by_pinch) && w && !strcmp(left.win, w->id)) {
		put_away = true;
		by_pinch = false;
		away_con = typing_con;
	}
	keyboard_put_away();
}

void
keyboard_field_left(void)
{
	left.field = typing_field;
	left.at = ui_now();
	copy_str(left.win, sizeof(left.win), win_find(typing_window) ? typing_window : "");
	call_over();
	ui_timer_stop(&alike_timer);
	if (by_itself) {
		// The next field may follow at once.
		ui_timer_stop(&leave_timer);
		leave_timer = ui_timer(NEXT_FIELD, leave, NULL);
	}
}

static void alike_waited(void *data);

static void
entered(bool waited)
{
	const struct field *f = &left.field, *now = &typing_field;
	const bool alike = !strcmp(typing_window, left.win) && now->hint == f->hint && now->purpose == f->purpose &&
	                   now->tells == f->tells && now->sum == f->sum;
	const bool elsewhere = put_away && away_con && typing_con && typing_con != away_con;
	const bool closes = !strcmp(typing_window, closing.win) && ui_now() - closing.at < CLOSING;
	ui_timer_stop(&leave_timer);
	ui_timer_stop(&alike_timer);
	// In a dialog it is another field. But while one comes up GTK 3 enters the field of the window behind it once more, for less
	// than a moment.
	if (alike && elsewhere && !waited && !keyboard_on()) {
		alike_timer = ui_timer(NEXT_FIELD, alike_waited, NULL);
		return;
	}
	// Applications leave and enter the same field again, for instance around a menu. Two empty fields of one window
	// look the same, but between them there is no pause, and no dialog that has closed.
	bool same = alike && !elsewhere && (now->sum || closes || ui_now() - left.at > 0.05 || typing_dialog_since(left.at));
	if (same && put_away && by_itself) {
		go_away(false); // it was there for a field of the shell in front of this one
	}
	if (same && (put_away || keyboard_on())) {
		return;
	}
	by_panel = !keyboard_on() && shell_front(); // opened after the window: one that comes up closes it (3.4)
	by_pinch = !by_panel && !keyboard_on() && typing_by_focus(); // the click into it, if there is one, says whether it is wanted
	put_away = by_panel || by_pinch;
	away_con = typing_con;
	if (keyboard_on()) {
		fit_layer();
	} else if (keyboard_comes() && !put_away) {
		by_itself = true;
		come_up();
	}
}

// psl-spaced puts the keyboard away when it opens a panel (3.4). One that was just on its way then, because of a field in a window,
// comes after the panel, and makes room all the same. One for a field of the panel itself, or that the user has called while the panel
// was there, comes after it as well when psl-spaced has started anew (8.1), and stays.
void
keyboard_behind_panel(void)
{
	typing_tapped_too_early();
	if (keyboard_on() && by_itself && !typing_for_own()) {
		note_put_away(typing_window[0]);
		by_panel = put_away;
		go_away(false);
	}
}

// The field is in a window that has come up only now. That has closed the panel for which the keyboard has made room.
void
keyboard_in_new_window(void)
{
	if (put_away && by_panel && !keyboard_on() && !shell_front() && keyboard_comes()) {
		put_away = by_panel = false;
		by_itself = true;
		come_up();
	}
}

static void
alike_waited(void *data)
{
	(void)data;
	alike_timer = 0;
	entered(true);
}

void
keyboard_field_entered(void)
{
	entered(false);
}

void
keyboard_field_changed(bool purpose)
{
	if (purpose) {
		fit_layer();
	}
	if (!typing_field.empty) {
		call_over();
	}
	panel_redraw_region(&kbd, "text");
}

/*
 * With a real keyboard this one does not come by itself. A small button at the place where the user has clicked into an empty
 * field calls it.
 */

#define CALL 64.0
#define CALL_AWAY 12.0 // from the point that was clicked
#define CALL_STAYS 5.0 // s

static bool calls; // it is there
static int call_timer, call_drop_timer;
static struct panel call;

static void
call_drop(void *data)
{
	(void)data;
	call_drop_timer = 0;
	panel_drop(&call);
}

static void
call_over(void)
{
	if (calls) {
		calls = false;
		ui_timer_stop(&call_timer);
		panel_hide(&call);
		call_drop_timer = ui_timer(2, call_drop, NULL); // the picture takes room at psl-spaced
	}
}

static void
call_waited(void *data)
{
	(void)data;
	call_timer = 0;
	if (call.down[0]) {
		call_timer = ui_timer(0.5, call_waited, NULL); // not from under a pinch
	} else {
		call_over();
	}
}

static void
call_show(const char *id, double x, double y)
{
	const struct win *w = win_find(id);
	if (!w) {
		return;
	}
	bool above = y + CALL_AWAY + CALL > w->h;
	calls = true;
	ui_timer_stop(&call_timer);
	ui_timer_stop(&call_drop_timer);
	panel_add(&call);
	panel_attach(&call, id, fmax(fmin(x, w->w - CALL / 2), CALL / 2), above ? y - CALL_AWAY : y + CALL_AWAY, above, 20);
	panel_show(&call, id);
	call_timer = ui_timer(CALL_STAYS, call_waited, NULL);
}

static void
call_draw(struct panel *p, cairo_t *cr)
{
	ui_plate(cr, CALL / 2 - 24, CALL / 2 - 24, 48, 48, 24);
	ui_round_button(p, cr, "call", "keyboard", CALL / 2, CALL / 2, 48, CALL, CALL, UI_FLAT);
}

static void
call_click(struct panel *p, const char *region, double x, double y)
{
	(void)p;
	(void)x;
	(void)y;
	if (calls && !strcmp(region, "call")) {
		put_away = false;
		by_itself = true; // it goes with the field
		come_up();
	}
}

static void
call_shown(struct panel *p, bool on, const char *why)
{
	(void)p;
	if (!on && strcmp(why, "asked") != 0) {
		call_over(); // also when only its window went away: it does not come back with it
	}
}

static struct panel call = {.id = "keyboard-call", .kind = "menu", .w = CALL, .h = CALL, .draw = call_draw,
                            .click = call_click, .hold = call_click, .shown = call_shown};

void
keyboard_real_key(void)
{
	call_over();
}

void
keyboard_window_focused(const struct win *w, bool by_hand)
{
	typing_window_focused(w, by_hand);
	if (!by_hand && by_pinch) {
		put_away = by_pinch = false; // that was about the time before
	}
}

void
keyboard_window_closes(const char *win)
{
	copy_str(closing.win, sizeof(closing.win), win);
	closing.at = ui_now();
}

void
keyboard_tapped(const char *win, double x, double y)
{
	if (keyboard_on()) {
		return; // it has been called meanwhile
	}
	if (keyboard_comes()) {
		put_away = false;
		by_itself = true;
		come_up();
	} else if (status.has_keyboard && typing_field.empty && !typing_words.input[0]) {
		call_show(win, x, y);
	}
}

static void
changed(unsigned what)
{
	static bool real, comes;
	if (status.has_keyboard != real) {
		real = !real;
		if (real && by_itself) {
			go_away(true);
		} else if (!real && !keyboard_on()) {
			typing_drop(); // nobody can go on with it
		}
		call_over();
	}
	if (keyboard_comes() != comes) {
		comes = !comes;
		typing_look(); // while it did not come by itself nobody has asked where the cursor is
	}
	typing_changed(what);
	if (!win_find(left.win)) {
		left.win[0] = 0; // the next window of this application may get the same name (10.3). What is in that is another field
	}
}

static void
message(const struct sm_msg *m)
{
	const char *id = sm_get_or(m, "id", "");
	if (!strcmp(m->verb, "tap")) {
		typing_tapped(id, sm_num_or(m, "x", 0), sm_num_or(m, "y", 0));
	} else if (!strcmp(m->verb, "moved") && !strcmp(id, kbd.id)) {
		double d = fmin(fmax(sm_num_or(m, "distance", settings.keyboard_distance), 0.3), 1); // 3.8
		if (fabs(d - settings.keyboard_distance) > 0.0005) {
			settings.keyboard_distance = d;
			settings_changed();
		}
	}
}

/*
 * A key is pressed.
 */

static const struct place *held; // the key that is held, when it is one that repeats
static struct
{
	xkb_keysym_t sym;
	bool shift, ctrl;
	bool pinyin; // it has begun with changing the pinyin, and does not go on in the application
	bool acts;   // it has begun to repeat
	int timer;
	char win[32]; // where it went down, and
	long con;     // typing_con there, or
	bool own;     // it was a field of the shell itself
} hold;

static bool
type_key(const struct key *k)
{
	hold.sym = key_sym(k);
	hold.shift = shift == SHIFT_ONCE && !typing_is_char(hold.sym);
	hold.ctrl = ctrl;
	hold.pinyin = typing_words.input[0];
	bool mark = chinese_mark(k);
	if (!typing_key(hold.sym, hold.shift, hold.ctrl, false)) {
		return false;
	}
	if (shift == SHIFT_ONCE || ctrl) {
		shift = shift == SHIFT_ONCE ? SHIFT_OFF : shift;
		ctrl = false;
		panel_redraw(&kbd);
	}
	// After a sign and a space, letters follow. After a Chinese mark there is no space.
	if (layer == SIGNS && (mark || (sign_typed && (hold.sym == ' ' || hold.sym == XKB_KEY_Return)))) {
		show_layer(LETTERS);
	}
	sign_typed = sign_typed || (hold.sym != ' ' && typing_is_char(hold.sym));
	return true;
}

static void
press(const struct key *k)
{
	double t = ui_now();
	switch (k->deed) {
	case SPACER: break;
	case TYPE: type_key(k); break;
	case SHIFT:
		// Once: for the next key. Twice quickly: until it is pressed again.
		if (shift == SHIFT_OFF) {
			shift = SHIFT_ONCE;
			shift_at = t;
		} else {
			shift = shift == SHIFT_ONCE && t - shift_at < 0.8 ? SHIFT_LOCKED : SHIFT_OFF;
		}
		panel_redraw(&kbd);
		break;
	case CTRL:
		ctrl = !ctrl;
		panel_redraw(&kbd);
		break;
	case SWITCH: show_layer(k->to); break;
	case LANGUAGE: typing_language(-1); break;
	case TURN: turn_list(k->by); break;
	}
}

// Another window is in front now, or a dialog. What is held does nothing there, as with a real keyboard.
static bool
hold_is_over(void)
{
	const struct win *w = win_focused();
	if (hold.own || typing_for_own()) {
		return hold.own != typing_for_own();
	}
	return strcmp(hold.win, w ? w->id : "") != 0 || (hold.con && typing_con && typing_con != hold.con);
}

static void
repeat(void *data)
{
	(void)data;
	hold.timer = 0;
	if (!held || !kbd.on || !ui_connected() || !ui_down(&kbd, held->region)) {
		held = NULL;
		return;
	}
	bool ok = !hold_is_over() && (hold.acts ? typing_key(hold.sym, hold.shift, hold.ctrl, hold.pinyin) : type_key(held->key));
	hold.acts = true;
	hold.timer = ok ? ui_timer(0.1, repeat, NULL) : 0;
}

// Notices that a key goes down or up: a panel is drawn again then.
static void
watch_held(void)
{
	const struct place *pl = kbd.down[0] ? place_find(kbd.down) : NULL;
	pl = pl && pl->key->repeats ? pl : NULL;
	if (pl != held) {
		ui_timer_stop(&hold.timer);
		const struct win *w = win_focused();
		held = pl;
		hold.acts = false;
		hold.timer = pl ? ui_timer(0.5, repeat, NULL) : 0;
		copy_str(hold.win, sizeof(hold.win), w ? w->id : "");
		hold.con = typing_con;
		hold.own = typing_for_own();
	}
}

// The settings come up in front of the user, at the page of the keyboard (9.9). It would be in the way there.
static void
open_settings(void)
{
	struct app *a = app_find("psl-settings");
	const char *rt = getenv("XDG_RUNTIME_DIR");
	char path[256];
	if (!a) {
		toast(T("The settings are not installed", "没有装设置"));
		return;
	}
	if (rt && snprintf(path, sizeof(path), "%s/psl-desktop/settings-page", rt) < (int)sizeof(path)) {
		write_file(path, "keyboard\n"); // without it they come up at the first page
	}
	if (keyboard_on()) {
		keyboard_toggle();
	}
	app_open(a, NULL);
}

static void
click(struct panel *p, const char *region, double x, double y)
{
	(void)p;
	(void)x;
	(void)y;
	const struct place *pl = place_find(region);
	const struct spot *spot = spot_find(region);
	bool done = pl && pl == held && hold.acts;
	held = NULL;
	ui_timer_stop(&hold.timer);
	if (!strcmp(region, "hide")) {
		if (keyboard_on()) { // it may have gone with its field a moment ago
			keyboard_toggle();
		}
	} else if (!strcmp(region, "settings")) {
		open_settings();
	} else if (!strcmp(region, "key:more")) {
		show_layer(layer == WORDS ? LETTERS : WORDS);
		if (layer == WORDS) {
			turn_list(0);
		}
	} else if (spot) {
		typing_pick(spot->word);
	} else if (pl && !done) {
		press(pl->key);
	}
	if (pl || spot) {
		lessons_key();
	}
}

/*
 * Drawing.
 */

// The language in use, and small the other one.
static void
draw_language(cairo_t *cr, double cx, double cy)
{
	bool zh = typing_chinese();
	double alpha = typing_secret() ? 0.35 : 1; // nothing can be changed there
	ui_text_mid(cr, zh ? "中" : "英", cx - 26, cy, 33,
	            (struct ui_text){.size = 29, .weight = 600, .alpha = alpha, .align = UI_CENTER});
	ui_text_mid(cr, zh ? "英" : "中", cx + 6, cy + 5, 21,
	            (struct ui_text){.size = 17, .rgb = UI_TEXT2, .alpha = 0.8 * alpha, .align = UI_CENTER});
}

static void
draw_key(struct panel *p, cairo_t *cr, const struct place *pl)
{
	const struct key *k = pl->key;
	bool hot = ui_hot(p, pl->region), down = ui_down(p, pl->region);
	bool on = (k->deed == SHIFT && shift) || (k->deed == CTRL && ctrl);
	bool types = k->deed == TYPE && typing_is_char(k->sym);
	double w = pl->w, h = ROW - GAP, cx = pl->x + w / 2, cy = pl->y + h / 2;
	uint32_t ground = down ? UI_RING : on ? UI_ACCENT : hot ? UI_TILE_HOT : UI_TILE;
	cairo_save(cr);
	if (down) {
		cairo_translate(cr, cx, cy);
		cairo_scale(cr, 0.95, 0.95);
		cairo_translate(cr, -cx, -cy);
	}
	ui_box(cr, pl->x, pl->y, w, h, 12, ground, types || hot || down || on ? 1 : 0.6);
	if (k->icon || k->deed == SHIFT) {
		ui_icon(cr, k->icon ? k->icon : shift == SHIFT_LOCKED ? "caps" : "shift", cx, cy, 31, UI_TEXT,
		        k->deed != TURN || can_turn(k->by) ? 1 : 0.3);
	} else if (k->deed == LANGUAGE) {
		draw_language(cr, cx, cy);
	} else if (k->text) {
		ui_text_mid(cr, k->text, pl->x, cy, w, (struct ui_text){.size = 19, .align = UI_CENTER});
	} else {
		// Signs are small in every font.
		char c[8];
		const char *mark = chinese_mark(k);
		xkb_keysym_to_utf8(key_sym(k), c, sizeof(c));
		ui_text_mid(cr, mark ? mark : c, pl->x, cy, w,
		            (struct ui_text){.size = g_ascii_isalnum(c[0]) ? 29 : 35, .align = UI_CENTER});
	}
	if (hot || down) {
		ui_ring(cr, pl->x, pl->y, w, h, 12);
	}
	cairo_restore(cr);
}

static void
draw_word(struct panel *p, cairo_t *cr, const struct spot *s)
{
	bool strip = s < spots + nstrip, hot = ui_hot(p, s->region), down = ui_down(p, s->region);
	// Above the words in the strip there is the pinyin.
	double x = s->x + GAP / 2, y = s->y + (strip ? 24 : GAP / 2), w = s->w - GAP, h = strip ? 40 : ROW - GAP;
	ui_region(p, s->region, UI_BUTTON, s->x, s->y, s->w, s->h);
	if (hot || down || s->word == 0) {
		ui_box(cr, x, y, w, h, 12, down ? UI_RING : hot ? UI_TILE_HOT : UI_TILE, 1);
	}
	ui_text_mid(cr, s->text, x, y + h / 2, w, word_style);
	if (hot || down) {
		ui_ring(cr, x, y, w, h, 12);
	}
}

const char *
text_tail(const char *s, double w, struct ui_text style)
{
	double have;
	while ((have = ui_text_width(s, style)) > w && *s) {
		// At least so many characters are too many.
		for (int n = (int)((have - w) / (2 * style.size)) + 1; n > 0 && *s; n--) {
			s = g_utf8_next_char(s);
		}
	}
	return s;
}

static void
draw_words(struct panel *p, cairo_t *cr)
{
	const struct ui_text style = {.size = 16, .rgb = UI_TEXT2};
	const double left = PAD + 14, room = MORE_X - left; // it begins where the first word does
	ui_region(p, "words", UI_AREA, 0, 0, WIDTH, STRIP);
	if (typing_waits()) {
		ui_text_mid(cr, T("Getting the words ready …", "正在准备词库…"), left, STRIP / 2 + 6, room,
		            (struct ui_text){.size = 20, .rgb = UI_TEXT2});
	} else if (typing_words.preedit[0]) {
		char before[sizeof(typing_words.preedit)];
		snprintf(before, sizeof(before), "%.*s", typing_words.cursor, typing_words.preedit);
		const char *s = text_tail(before, room - 4, style); // the cursor is always there
		ui_text_mid(cr, typing_words.preedit + (s - before), left, 13, room, style);
		ui_box(cr, left + ui_text_width(s, style) + 1, 4, 2, 18, 1, UI_RING, 1);
	}
	for (int i = 0; i < nspots; i++) {
		draw_word(p, cr, &spots[i]);
	}
	if (layer == WORDS || next_word()) {
		bool hot = ui_hot(p, "key:more"), down = ui_down(p, "key:more");
		const double x = MORE_X + GAP / 2, y = 12, w = WIDTH - PAD - GAP / 2 - x, h = STRIP - y;
		ui_region(p, "key:more", UI_BUTTON, MORE_X, 0, WIDTH - MORE_X, STRIP);
		ui_box(cr, x, y, w, h, 12, down ? UI_RING : hot ? UI_TILE_HOT : UI_TILE, hot || down ? 1 : 0.6);
		ui_icon(cr, layer == WORDS ? "chevron-up" : "chevron-down", x + w / 2, y + h / 2, 26, UI_TEXT, 1);
		if (hot || down) {
			ui_ring(cr, x, y, w, h, 12);
		}
	}
}

// The text in front of the cursor, so that nobody has to look up at the window after every word. It ends at the cursor,
// also when it turns out a little narrower than measured, and fades out where it is cut. What is still pinyin is underlined.
static void
draw_text(cairo_t *cr)
{
	const double cy = (BAR + HEIGHT) / 2;
	const struct ui_text style = {.size = 17, .weight = 400, .rgb = UI_TEXT2, .align = UI_RIGHT};
	const char *before = typing_before() ? typing_before() : "";
	char text[sizeof(typing_field.before) + sizeof(typing_words.preedit)];
	snprintf(text, sizeof(text), "%s%.*s", before, typing_words.cursor, typing_words.preedit);
	const char *s = text_tail(text, TEXT_W, style);
	double have = ui_text_width(s, style), pinyin = ui_text_width(text + strlen(before), style);
	cairo_pattern_t *fade = cairo_pattern_create_linear(TEXT_X, 0, TEXT_X + 32, 0);
	cairo_pattern_add_color_stop_rgba(fade, 0, 0, 0, 0, s > text ? 0 : 1);
	cairo_pattern_add_color_stop_rgba(fade, 1, 0, 0, 0, 1);
	cairo_save(cr);
	cairo_rectangle(cr, TEXT_X - 8, BAR, TEXT_W + 16, HEIGHT - BAR);
	cairo_clip(cr);
	cairo_push_group(cr);
	ui_text_mid(cr, s, TEXT_X - 8, cy, have + 8, style);
	ui_box(cr, TEXT_X + have - fmin(pinyin, have), cy + 13, fmin(pinyin, have), 1.5, 0, UI_TEXT2, 1);
	cairo_pop_group_to_source(cr);
	cairo_mask(cr, fade);
	cairo_restore(cr);
	cairo_pattern_destroy(fade);
	ui_box(cr, TEXT_X + have + 1, cy - 11, 2, 22, 1, UI_RING, 1);
}

static void
draw_bar(struct panel *p, cairo_t *cr)
{
	const double cx = WIDTH / 2, cy = (BAR + HEIGHT) / 2;
	bool hot = ui_hot(p, "move") || ui_down(p, "move");
	ui_region(p, "text", UI_AREA, TEXT_X, BAR, TEXT_W + 8, HEIGHT - BAR);
	ui_region(p, "move", UI_MOVES, cx - 104, BAR, 208, HEIGHT - BAR);
	ui_box(cr, cx - 72, cy - 18, 144, 36, 18, hot ? UI_TILE_HOT : UI_TILE, hot ? 1 : 0.5);
	ui_box(cr, cx - 24, cy - 2.5, 48, 5, 2.5, UI_TEXT, 0.9);
	if (hot) {
		ui_ring(cr, cx - 72, cy - 18, 144, 36, 18);
	}
	ui_round_button(p, cr, "hide", "keyboard-hide", WIDTH - PAD - GAP / 2 - 20, cy, 40, 72, HEIGHT - BAR, 0);
	ui_tip(p, "hide", T("Put away", "收起"));
	if (!typing_for_own()) { // what goes on there would be left behind the window of the settings
		ui_round_button(p, cr, "settings", "settings", PAD + GAP / 2 + 20, cy, 40, 72, HEIGHT - BAR, 0);
		ui_tip(p, "settings", T("Keyboard settings", "键盘设置"));
	}
}

static void
draw(struct panel *p, cairo_t *cr)
{
	double x0, y0, x1, y1, top = typing_chinese() ? 0 : STRIP;
	cairo_clip_extents(cr, &x0, &y0, &x1, &y1);
	ui_region(p, "plate", UI_AREA, 0, top, WIDTH, HEIGHT - top);
	// The dock is often right behind it and must not shine through between the keys.
	ui_box(cr, 0, top, WIDTH, HEIGHT - top, 28, UI_PLATE, 1);
	ui_plate(cr, 0, top, WIDTH, HEIGHT - top, 28);
	for (int i = 0; i < nplaces[layer]; i++) {
		const struct place *pl = &places[layer][i];
		ui_region(p, pl->region, UI_BUTTON, pl->hx, pl->hy, pl->hw, pl->hh);
		// Most of them have not changed: another key is looked at.
		if (pl->x < x1 && pl->x + pl->w > x0 && pl->y < y1 && pl->y + ROW > y0) {
			draw_key(p, cr, pl);
		}
	}
	if (typing_chinese()) {
		draw_words(p, cr);
	}
	draw_bar(p, cr);
	bool text = typing_before() || typing_words.preedit[0];
	if (text && y1 > BAR && x0 < TEXT_X + TEXT_W + 8) {
		draw_text(cr);
	}
	if (!ui_offline) {
		watch_held();
	}
}

static struct panel kbd = {.id = "keyboard", .kind = "keyboard", .w = WIDTH, .h = HEIGHT, .draw = draw,
                           .click = click, .hold = click, .shown = shown};

/*
 * The part.
 */

static void
start(void)
{
	lay_out_all();
	panel_add(&kbd);
	typing_start();
}

// keyboard: brings it up or puts it away. typing [zh|en]: whether letters are pinyin, or the other way than now.
// type <text>: types this, for tests; one space between two words.
static bool
command(int argc, char **argv)
{
	if (argc == 1 && !strcmp(argv[0], "keyboard")) {
		keyboard_toggle();
		return true;
	}
	if (!strcmp(argv[0], "typing") && (argc == 1 || (argc == 2 && (!strcmp(argv[1], "zh") || !strcmp(argv[1], "en"))))) {
		typing_language(argc == 1 ? -1 : !strcmp(argv[1], "zh"));
		return true;
	}
	if (strcmp(argv[0], "type") != 0) {
		return false;
	}
	for (int i = 1; i < argc; i++) {
		typing_text(i > 1 ? " " : "");
		typing_text(argv[i]);
	}
	return true;
}

static void
sample_words(const char *input, const char *preedit, const char *const words[])
{
	typing_words = (struct pinyin){.cursor = (int)strlen(preedit), .more = true};
	copy_str(typing_words.input, sizeof(typing_words.input), input);
	copy_str(typing_words.preedit, sizeof(typing_words.preedit), preedit);
	for (; words[typing_words.n]; typing_words.n++) {
		copy_str(typing_words.word[typing_words.n], sizeof(typing_words.word[0]), words[typing_words.n]);
	}
	fill_strip();
}

static void
shots(const char *dir)
{
	static const char *const none[] = {NULL};
	static const char *const morning[] = {"早上", "早", "造", "遭", "糟", "枣", "澡", "灶", "藻", NULL};
	static const char *const sentence[] = {"明天早上七点半的火车", "明天早上", "明天", "名田", "明", "名", "命", "鸣", "铭", NULL};
	static const char *const more[] = {"皂", "蚤", "躁", "噪", "燥", "凿", "早上好", "早上七点", "早市", "早退", "早恋", "早年",
	                                   "早期", "早日", "早晚", "早餐", "早饭", "早就", "早先", "早晨", "早已", "枣红", "糟糕"};
	lay_out_all();
	typing_field = (struct field){.active = true, .tells = true};
	copy_str(typing_field.before, sizeof(typing_field.before),
	         T("The train to the coast leaves at half past seven", "明天早上七点半的火车去海边"));
	copy_str(settings.typing, sizeof(settings.typing), "en");
	ui_shot(&kbd, dir, "", "key:g", NULL);
	ui_shot(&kbd, dir, "-pressed", "key:h", "key:h");
	ui_shot(&kbd, dir, "-move", "move", NULL);
	shift = SHIFT_ONCE;
	ui_shot(&kbd, dir, "-shift", "key:shift", NULL);
	shift = SHIFT_LOCKED;
	ui_shot(&kbd, dir, "-caps", "hide", NULL);
	shift = SHIFT_OFF;
	ui_shot(&kbd, dir, "-settings", "settings", NULL);
	ui_shot(&call, dir, "", NULL, NULL);
	ui_shot(&call, dir, "-hot", "call", NULL);

	copy_str(settings.typing, sizeof(settings.typing), "zh");
	copy_str(typing_field.before, sizeof(typing_field.before), T("See you ", "明天"));
	ui_shot(&kbd, dir, "-zh", "key:language", NULL);
	sample_words("zaoshang", "zao shang", morning);
	ui_shot(&kbd, dir, "-words", "key:word-1", NULL);
	real_shots(dir);
	sample_words("mingtianzaoshangqidianbandehuoche", "ming tian zao shang qi dian ban de huo che", sentence);
	ui_shot(&kbd, dir, "-sentence", "key:more", NULL);
	sample_words("zao", "zao", morning);
	typing_more = (struct pinyin){.from = nstrip, .more = true};
	for (; typing_more.n < (int)G_N_ELEMENTS(more); typing_more.n++) {
		copy_str(typing_more.word[typing_more.n], sizeof(typing_more.word[0]), more[typing_more.n]);
	}
	layer = WORDS;
	starts[0] = nstrip;
	fill_list();
	ui_shot(&kbd, dir, "-list", "key:word-15", NULL);
	sample_words("", "", none);
	layer = SIGNS;
	ui_shot(&kbd, dir, "-zh-signs", "key:question", NULL);
	layer = LETTERS;
	typing_field = (struct field){.active = true, .purpose = PURPOSE_PASSWORD};
	ui_shot(&kbd, dir, "-password", "key:language", NULL);

	typing_field = (struct field){0};
	copy_str(settings.typing, sizeof(settings.typing), "en");
	layer = SIGNS;
	ctrl = true;
	ui_shot(&kbd, dir, "-signs", "key:slash", NULL);
	ctrl = false;
	layer = DIGITS;
	ui_shot(&kbd, dir, "-digits", "key:5", NULL);
	layer = LETTERS;
}

const struct part part_keyboard = {.name = "keyboard", .start = start, .changed = changed, .command = command,
                                   .message = message, .shots = shots};
