// SPDX-License-Identifier: BSL-1.0
/*
 * keyboard.c - the on-screen keyboard (desktop/docs/05-shell.md 3.8, 9.7, 9.8): its keys, the way from a key to the
 * application, and when it comes and goes by itself.
 *
 * To type, psl-shell is a client of the Wayland compositor. Text goes into the focused text field through
 * zwp_input_method_v2, which also tells when such a field is entered and left. What is not text, and everything for a
 * terminal or a window without such a field, is pressed on the keys of a zwp_virtual_keyboard_v1 with a US keymap.
 *
 * What is typed is never written to a log.
 */
#define _GNU_SOURCE
#include "shell.h"

#include "input-method-unstable-v2-client-protocol.h"
#include "virtual-keyboard-unstable-v1-client-protocol.h"

#include <errno.h>
#include <glib.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#include <wayland-client.h>
#include <xkbcommon/xkbcommon.h>

static struct panel kbd;

/*
 * The keys. A row is 720 dp wide. What can be hit reaches from key to key and to the edges of the panel, so that no
 * glance is lost between two keys; the keys that are drawn are GAP smaller.
 */

#define WIDTH 744.0
#define HEIGHT 400.0
#define PAD 12.0
#define ROW 64.0
#define ROWS 5
#define GAP 8.0
#define BAR 344.0 // the bar with the handle begins here; the last row of keys can be hit down to it
#define TEXT_X (PAD + GAP / 2) // in the bar: what has been typed
#define TEXT_W 216.0

enum layer
{
	LETTERS,
	SIGNS,
	DIGITS,
	LAYERS,
};

enum deed
{
	SPACER, // not a key
	TYPE,
	SHIFT,
	CTRL,
	SWITCH, // to another layer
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
#define SPACE {.deed = TYPE, .w = 231, .name = "space", .icon = "space", .sym = ' '}
#define ENTER {.deed = TYPE, .w = 132, .name = "enter", .icon = "enter", .sym = XKB_KEY_Return}
#define BACKSPACE \
	{.deed = TYPE, .w = 132, .name = "backspace", .icon = "backspace", .sym = XKB_KEY_BackSpace, .repeats = true}
// The last row, the same everywhere but for its first key
#define LAST_ROW(first) first, LEFT, RIGHT, SIGN(','), SPACE, SIGN('.'), ENTER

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

static struct place // of a key in its layer
{
	const struct key *key;
	char region[32];
	double x, y;           // of the key that is drawn
	double hx, hy, hw, hh; // what can be hit
} places[LAYERS][56];
static int nplaces[LAYERS];

static void
lay_out(enum layer layer, const struct key *keys, int n)
{
	double x = PAD;
	int row = 0;
	struct place *pl = places[layer];
	for (int i = 0; i < n; i++) {
		const struct key *k = &keys[i];
		if (k->deed != SPACER) {
			char name[24];
			if (!k->name) {
				xkb_keysym_get_name(k->sym, name, sizeof(name));
			}
			pl = &places[layer][nplaces[layer]++];
			pl->key = k;
			snprintf(pl->region, sizeof(pl->region), "key:%s", k->name ? k->name : name);
			pl->x = x + GAP / 2;
			pl->y = PAD + row * ROW + GAP / 2;
			pl->hx = x > PAD ? x : 0;
			pl->hy = row > 0 ? PAD + row * ROW : 0;
			pl->hh = (row < ROWS - 1 ? PAD + (row + 1) * ROW : BAR) - pl->hy;
		}
		x += k->w;
		bool last = x > WIDTH - PAD - 1;
		pl->hw = (last ? WIDTH : x) - pl->hx;
		if (last) {
			x = PAD;
			row++;
		}
	}
}

static void
lay_out_all(void)
{
	lay_out(LETTERS, letters, sizeof(letters) / sizeof(letters[0]));
	lay_out(SIGNS, signs, sizeof(signs) / sizeof(signs[0]));
	lay_out(DIGITS, digits, sizeof(digits) / sizeof(digits[0]));
}

static enum layer layer;
static bool sign_typed; // since this layer was shown
static enum { SHIFT_OFF, SHIFT_ONCE, SHIFT_LOCKED } shift;
static double shift_at; // when it was pressed
static bool ctrl;       // for the next key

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

/*
 * The text field that has the focus, as the input method sees it.
 */

// From zwp_text_input_v3, the protocol of the applications
enum
{
	HINT_HIDDEN = 0x40,
	HINT_SENSITIVE = 0x80,
	PURPOSE_DIGITS = 2,
	PURPOSE_NUMBER = 3,
	PURPOSE_PHONE = 4,
	PURPOSE_PASSWORD = 8,
	PURPOSE_PIN = 9,
	PURPOSE_DATE = 10,
	PURPOSE_TIME = 11,
	PURPOSE_DATETIME = 12,
	PURPOSE_TERMINAL = 13,
};

struct field
{
	bool active;
	uint32_t hint, purpose;
	bool tells;       // the application tells what is in it
	uint32_t sum;     // of all its text, to know the field again; 0: empty
	char before[128]; // the end of the line in front of the cursor
};
static struct field next; // what the events say; it counts when "done" comes
static struct field now;
static bool entered;      // there was an "activate" since the last "done"
static char inside[32];   // the window it is in, "": none that the user sees

/*
 * Connection to the compositor.
 */

static struct
{
	struct wl_display *display; // NULL: there is none
	struct wl_registry *registry;
	struct wl_seat *seat;
	struct zwp_virtual_keyboard_manager_v1 *keys_manager;
	struct zwp_virtual_keyboard_v1 *keys;
	struct zwp_input_method_manager_v2 *text_manager;
	struct zwp_input_method_v2 *text;
	uint32_t names[3]; // of the seat and the managers in the registry
	bool over;         // one of them went away
	int retry;         // timer

	uint32_t serial;          // how many "done" have come
	struct wl_callback *echo; // comes when the compositor reads the text that was sent last
	uint32_t echo_serial;     // the serial it was sent with
	int echo_count;           // and how many strokes it was
} wl;

static struct xkb_keymap *keymap;
static int keymap_fd = -1;
static uint32_t keymap_size, mod_shift, mod_ctrl;

static void on_compositor(int fd, short revents, void *data);

static void
flush(void)
{
	// What does not fit into the socket goes out when there is room again. A broken connection shows when it is read.
	bool full = wl_display_flush(wl.display) < 0 && errno == EAGAIN;
	ui_watch(wl_display_get_fd(wl.display), full ? POLLIN | POLLOUT : POLLIN, on_compositor, NULL);
}

/*
 * What is typed, on its way to the application.
 */

struct stroke
{
	xkb_keysym_t sym;
	bool shift, ctrl; // held with it. Shift that sym needs by itself, as "A" does, is not said here
};
static struct stroke strokes[1100]; // more than a command can hold
static int nstrokes;

static bool
is_char(xkb_keysym_t sym)
{
	uint32_t c = xkb_keysym_to_utf32(sym);
	return c >= ' ' && c != 0x7f;
}

// Where sym is on the US keyboard: evdev number of the key, and whether it needs shift.
static bool
find_key(xkb_keysym_t sym, uint32_t *code, bool *upper)
{
	if (!keymap) {
		return false;
	}
	for (xkb_keycode_t k = xkb_keymap_min_keycode(keymap); k <= xkb_keymap_max_keycode(keymap); k++) {
		for (xkb_level_index_t level = 0; level < 2; level++) {
			const xkb_keysym_t *syms;
			if (xkb_keymap_key_get_syms_by_level(keymap, k, 0, level, &syms) == 1 && syms[0] == sym) {
				*code = k - 8;
				*upper = level == 1;
				return true;
			}
		}
	}
	return false;
}

// A terminal gets keys, as from any other keyboard, and only characters that the keymap does not have as text.
// Backspace is a key everywhere: delete_surrounding_text leaves what is selected alone (GTK 3 deletes the character
// next to it), and it wants to know how many bytes that character has, which not every application tells.
static bool
goes_as_text(const struct stroke *s)
{
	uint32_t code;
	bool upper;
	return wl.text && now.active && !s->ctrl && is_char(s->sym) &&
	       (now.purpose != PURPOSE_TERMINAL || !find_key(s->sym, &code, &upper));
}

static bool
press_key(const struct stroke *s)
{
	uint32_t code;
	bool upper;
	if (!wl.keys || !find_key(s->sym, &code, &upper)) {
		return false;
	}
	uint32_t mods = (upper || s->shift ? mod_shift : 0) | (s->ctrl ? mod_ctrl : 0);
	uint32_t ms = (uint32_t)(uint64_t)(ui_now() * 1000);
	if (mods) {
		zwp_virtual_keyboard_v1_modifiers(wl.keys, mods, 0, 0, 0);
	}
	zwp_virtual_keyboard_v1_key(wl.keys, ms, code, WL_KEYBOARD_KEY_STATE_PRESSED);
	zwp_virtual_keyboard_v1_key(wl.keys, ms, code, WL_KEYBOARD_KEY_STATE_RELEASED);
	if (mods) {
		zwp_virtual_keyboard_v1_modifiers(wl.keys, 0, 0, 0, 0);
	}
	return true;
}

static void on_echo(void *data, struct wl_callback *cb, uint32_t unused);
static const struct wl_callback_listener echo_events = {.done = on_echo};

// Sends the first strokes, as many as are text.
static void
send_text(void)
{
	char text[1024];
	size_t len = 0;
	int n = 0;
	while (n < nstrokes && len + 8 <= sizeof(text) && goes_as_text(&strokes[n])) {
		len += (size_t)xkb_keysym_to_utf8(strokes[n++].sym, text + len, sizeof(text) - len) - 1;
	}
	wl.echo = wl_display_sync(wl.display);
	wl_callback_add_listener(wl.echo, &echo_events, NULL);
	wl.echo_serial = wl.serial;
	wl.echo_count = n;
	zwp_input_method_v2_commit_string(wl.text, text);
	zwp_input_method_v2_commit(wl.text, wl.serial);
}

static void
send_strokes(void)
{
	int sent = 0, lost = 0;
	while (sent < nstrokes && !wl.echo) {
		if (!goes_as_text(&strokes[sent])) {
			lost += !press_key(&strokes[sent++]);
			continue;
		}
		nstrokes -= sent;
		memmove(strokes, strokes + sent, (size_t)nstrokes * sizeof(strokes[0]));
		sent = 0;
		send_text();
	}
	nstrokes -= sent;
	memmove(strokes, strokes + sent, (size_t)nstrokes * sizeof(strokes[0]));
	if (lost) {
		fprintf(stderr, "psl-shell: %d characters or keys could not be typed\n", lost);
	}
	if (wl.display) {
		flush();
	}
}

// sway ignores text whose serial is out of date, which happens when the application says something about its field in
// the same moment. The echo was asked for right in front of the text: every "done" that came too late for it is here
// now, so that it is known whether the text counts. If not, it is sent again.
static void
on_echo(void *data, struct wl_callback *cb, uint32_t unused)
{
	(void)data;
	(void)unused;
	wl_callback_destroy(cb);
	wl.echo = NULL;
	if (wl.serial == wl.echo_serial) {
		nstrokes -= wl.echo_count;
		memmove(strokes, strokes + wl.echo_count, (size_t)nstrokes * sizeof(strokes[0]));
	}
	send_strokes();
}

static void
add_stroke(struct stroke s)
{
	if (nstrokes < (int)(sizeof(strokes) / sizeof(strokes[0]))) {
		strokes[nstrokes++] = s;
	}
}

/*
 * It comes and goes.
 */

static bool by_itself; // it came up because a field was entered
static bool put_away;  // the user has closed it in the field that is or was the last one
static struct          // the last field that was left
{
	struct field field;
	char win[32];
	double at;
} left;
static int leave_timer;

static void
fit_layer(void)
{
	switch (now.purpose) {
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

static void
come_up(void)
{
	shift = SHIFT_OFF;
	ctrl = false;
	fit_layer();
	panel_show(&kbd, NULL);
	tell_control();
}

static void
go_away(void)
{
	by_itself = false;
	ui_timer_stop(&leave_timer);
	panel_hide(&kbd);
	tell_control();
}

bool
keyboard_on(void)
{
	return panel_wanted(&kbd);
}

void
keyboard_toggle(void)
{
	put_away = keyboard_on() && inside[0];
	if (keyboard_on()) {
		go_away();
	} else {
		come_up();
	}
}

static void
shown(struct panel *p, bool on, const char *why)
{
	// psl-spaced has closed it by itself.
	if (!on && !panel_wanted(p) && strcmp(why, "asked") != 0) {
		put_away = inside[0];
		go_away();
	}
}

static void
leave(void *data)
{
	(void)data;
	go_away();
}

static void
field_left(void)
{
	left.field = now;
	left.at = ui_now();
	copy_str(left.win, sizeof(left.win), inside);
	inside[0] = 0;
	if (by_itself) {
		// The next field may follow at once.
		ui_timer_stop(&leave_timer);
		leave_timer = ui_timer(0.3, leave, NULL);
	}
}

static void
field_entered(const char *win)
{
	const struct field *f = &left.field;
	copy_str(inside, sizeof(inside), win);
	ui_timer_stop(&leave_timer);
	// Applications leave and enter the same field again, for instance around a menu. Two empty fields of one window
	// look the same, but between them there is no pause.
	bool same = !strcmp(inside, left.win) && now.hint == f->hint && now.purpose == f->purpose &&
	            now.tells == f->tells && now.sum == f->sum && (now.sum || ui_now() - left.at > 0.05);
	if (same && (put_away || keyboard_on())) {
		return;
	}
	put_away = false;
	if (keyboard_on()) {
		fit_layer();
	} else if (strcmp(settings.keyboard, "asked") != 0 && !status.has_keyboard) {
		by_itself = true;
		come_up();
	}
}

// Takes over what the events have said.
static void
field_update(void)
{
	struct field old = now;
	if (next.purpose == PURPOSE_PASSWORD || next.purpose == PURPOSE_PIN ||
	    (next.hint & (HINT_HIDDEN | HINT_SENSITIVE))) {
		next.tells = false;
		next.sum = 0;
		next.before[0] = 0;
	}
	if (inside[0] && (entered || !next.active)) {
		field_left();
	}
	now = next;
	entered = false;
	const struct win *w = win_focused();
	if (now.active && w && !inside[0]) {
		field_entered(w->id);
	} else if (inside[0] && now.purpose != old.purpose) {
		fit_layer();
	}
	if (now.active != old.active || now.tells != old.tells || strcmp(now.before, old.before) != 0) {
		panel_redraw_region(&kbd, "text");
	}
}

// sway leaves the focus with a window that the user has minimised.
static void
changed(unsigned what)
{
	if ((what & CH_STATUS) && by_itself && status.has_keyboard) {
		go_away(); // a real one has been connected
	}
	if (!(what & CH_WINS)) {
		return;
	}
	const struct win *w = win_focused();
	if (inside[0] && !w) {
		field_left();
	} else if (now.active && w && !inside[0]) {
		field_entered(w->id);
	}
}

/*
 * What the compositor says.
 */

static void
on_activate(void *data, struct zwp_input_method_v2 *im)
{
	(void)data;
	(void)im;
	next = (struct field){.active = true};
	entered = true;
}

static void
on_deactivate(void *data, struct zwp_input_method_v2 *im)
{
	(void)data;
	(void)im;
	next = (struct field){0};
	entered = false;
}

static void
on_surrounding_text(void *data, struct zwp_input_method_v2 *im, const char *text, uint32_t cursor, uint32_t anchor)
{
	(void)data;
	(void)im;
	(void)anchor;
	size_t end = strlen(text);
	next.tells = true;
	next.sum = 0;
	for (size_t i = 0; i < end; i++) {
		next.sum = next.sum * 31 + (unsigned char)text[i] + 1;
	}
	end = cursor < end ? cursor : end;
	size_t from = end < sizeof(next.before) ? 0 : end - sizeof(next.before) + 1;
	while (from < end && ((unsigned char)text[from] & 0xc0) == 0x80) {
		from++;
	}
	for (size_t i = from; i < end; i++) {
		from = text[i] == '\n' ? i + 1 : from;
	}
	memcpy(next.before, text + from, end - from);
	next.before[end - from] = 0;
	if (!g_utf8_validate(next.before, -1, NULL)) {
		next.before[0] = 0;
	}
}

static void
on_text_change_cause(void *data, struct zwp_input_method_v2 *im, uint32_t cause)
{
	(void)data;
	(void)im;
	(void)cause;
}

static void
on_content_type(void *data, struct zwp_input_method_v2 *im, uint32_t hint, uint32_t purpose)
{
	(void)data;
	(void)im;
	next.hint = hint;
	next.purpose = purpose;
}

static void
on_done(void *data, struct zwp_input_method_v2 *im)
{
	(void)data;
	(void)im;
	wl.serial++;
	field_update();
}

static void set_up(void *data);

static void
on_unavailable(void *data, struct zwp_input_method_v2 *im)
{
	(void)data;
	static bool said;
	if (!said) {
		fprintf(stderr, "psl-shell: another input method is running: the keyboard does not come up by itself\n");
		said = true;
	}
	zwp_input_method_v2_destroy(im);
	wl.text = NULL;
	next = (struct field){0};
	field_update();
	wl.retry = ui_timer(5, set_up, NULL);
}

static const struct zwp_input_method_v2_listener text_events = {
    .activate = on_activate,
    .deactivate = on_deactivate,
    .surrounding_text = on_surrounding_text,
    .text_change_cause = on_text_change_cause,
    .content_type = on_content_type,
    .done = on_done,
    .unavailable = on_unavailable,
};

// Makes what can be made from the globals that are known. The keyboard is made long before it is needed: applications
// see that there is one and have the time to listen to it.
static void
set_up(void *data)
{
	(void)data;
	ui_timer_stop(&wl.retry);
	if (wl.seat && wl.keys_manager && !wl.keys && keymap) {
		wl.keys = zwp_virtual_keyboard_manager_v1_create_virtual_keyboard(wl.keys_manager, wl.seat);
		zwp_virtual_keyboard_v1_keymap(wl.keys, WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1, keymap_fd, keymap_size);
	}
	if (wl.seat && wl.text_manager && !wl.text) {
		wl.serial = 0;
		wl.text = zwp_input_method_manager_v2_get_input_method(wl.text_manager, wl.seat);
		zwp_input_method_v2_add_listener(wl.text, &text_events, NULL);
	}
	flush();
}

static void
on_global(void *data, struct wl_registry *reg, uint32_t name, const char *interface, uint32_t version)
{
	(void)data;
	(void)version;
	if (!wl.seat && !strcmp(interface, wl_seat_interface.name)) {
		wl.seat = wl_registry_bind(reg, name, &wl_seat_interface, 1);
		wl.names[0] = name;
	} else if (!wl.keys_manager && !strcmp(interface, zwp_virtual_keyboard_manager_v1_interface.name)) {
		wl.keys_manager = wl_registry_bind(reg, name, &zwp_virtual_keyboard_manager_v1_interface, 1);
		wl.names[1] = name;
	} else if (!wl.text_manager && !strcmp(interface, zwp_input_method_manager_v2_interface.name)) {
		wl.text_manager = wl_registry_bind(reg, name, &zwp_input_method_manager_v2_interface, 1);
		wl.names[2] = name;
	} else {
		return;
	}
	set_up(NULL);
}

static void
on_global_remove(void *data, struct wl_registry *reg, uint32_t name)
{
	(void)data;
	(void)reg;
	wl.over = wl.over || name == wl.names[0] || name == wl.names[1] || name == wl.names[2];
}

static const struct wl_registry_listener registry_events = {.global = on_global, .global_remove = on_global_remove};

static void
connect_compositor(void *data)
{
	(void)data;
	static bool said;
	wl.retry = 0;
	wl.display = wl_display_connect(NULL);
	if (!wl.display) {
		if (!said) {
			fprintf(stderr, "psl-shell: no connection to the compositor, the keyboard cannot type\n");
			said = true;
		}
		wl.retry = ui_timer(1, connect_compositor, NULL);
		return;
	}
	said = false;
	wl.registry = wl_display_get_registry(wl.display);
	wl_registry_add_listener(wl.registry, &registry_events, NULL);
	flush();
}

static void
disconnected(void)
{
	fprintf(stderr, "psl-shell: the connection to the compositor has ended\n");
	ui_unwatch(wl_display_get_fd(wl.display));
	ui_timer_stop(&wl.retry);
	if (wl.echo) {
		wl_callback_destroy(wl.echo);
	}
	if (wl.text) {
		zwp_input_method_v2_destroy(wl.text);
	}
	if (wl.text_manager) {
		zwp_input_method_manager_v2_destroy(wl.text_manager);
	}
	if (wl.keys) {
		zwp_virtual_keyboard_v1_destroy(wl.keys);
	}
	if (wl.keys_manager) {
		zwp_virtual_keyboard_manager_v1_destroy(wl.keys_manager);
	}
	if (wl.seat) {
		wl_seat_destroy(wl.seat);
	}
	wl_registry_destroy(wl.registry);
	wl_display_disconnect(wl.display);
	memset(&wl, 0, sizeof(wl));
	nstrokes = 0;
	next = (struct field){0};
	field_update();
	wl.retry = ui_timer(1, connect_compositor, NULL);
}

static void
on_compositor(int fd, short revents, void *data)
{
	(void)fd;
	(void)data;
	bool ok = true;
	while (ok && wl_display_prepare_read(wl.display) != 0) {
		ok = wl_display_dispatch_pending(wl.display) >= 0;
	}
	ok = ok && wl_display_read_events(wl.display) >= 0 && wl_display_dispatch_pending(wl.display) >= 0;
	// libwayland reports no error when the compositor has ended in the middle of a message.
	if (!ok || wl.over || (revents & POLLHUP)) {
		disconnected();
	} else {
		flush();
	}
}

static void
make_keymap(void)
{
	struct xkb_context *ctx = xkb_context_new(XKB_CONTEXT_NO_ENVIRONMENT_NAMES);
	struct xkb_rule_names names = {.rules = "evdev", .model = "pc105", .layout = "us"};
	keymap = ctx ? xkb_keymap_new_from_names(ctx, &names, XKB_KEYMAP_COMPILE_NO_FLAGS) : NULL;
	xkb_context_unref(ctx);
	char *text = keymap ? xkb_keymap_get_as_string(keymap, XKB_KEYMAP_FORMAT_TEXT_V1) : NULL;
	size_t size = text ? strlen(text) + 1 : 0;
	keymap_fd = memfd_create("psl-shell-keymap", MFD_CLOEXEC);
	if (!text || keymap_fd < 0 || write(keymap_fd, text, size) != (ssize_t)size) {
		fprintf(stderr, "psl-shell: there is no US keymap, the keyboard types only into text fields\n");
		xkb_keymap_unref(keymap);
		keymap = NULL;
	} else {
		keymap_size = (uint32_t)size;
		mod_shift = 1u << xkb_keymap_mod_get_index(keymap, XKB_MOD_NAME_SHIFT);
		mod_ctrl = 1u << xkb_keymap_mod_get_index(keymap, XKB_MOD_NAME_CTRL);
	}
	free(text);
}

/*
 * A key is pressed.
 */

static const struct place *held; // the key that is held, when it is one that repeats
static struct stroke held_stroke;
static bool held_acts;           // it has begun to repeat
static int held_timer;

// false: it cannot be typed, and the user has been told why
static bool
type_stroke(struct stroke s)
{
	if (!win_focused()) {
		toast(T("There is no window to type into", "没有可以打字的窗口"));
		return false;
	}
	if (!wl.keys && !goes_as_text(&s)) {
		toast(T("Typing does not work: no connection to the applications", "现在不能打字：没有连上应用"));
		return false;
	}
	add_stroke(s);
	send_strokes();
	return true;
}

static bool
type_key(const struct key *k)
{
	xkb_keysym_t sym = key_sym(k);
	held_stroke = (struct stroke){.sym = sym, .shift = shift == SHIFT_ONCE && !is_char(sym), .ctrl = ctrl};
	if (!type_stroke(held_stroke)) {
		return false;
	}
	if (shift == SHIFT_ONCE || ctrl) {
		shift = shift == SHIFT_ONCE ? SHIFT_OFF : shift;
		ctrl = false;
		panel_redraw(&kbd);
	}
	// After a sign and a space, letters follow.
	if (layer == SIGNS && sign_typed && (sym == ' ' || sym == XKB_KEY_Return)) {
		show_layer(LETTERS);
	}
	sign_typed = sign_typed || (sym != ' ' && is_char(sym));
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
	}
}

static void
repeat(void *data)
{
	(void)data;
	held_timer = 0;
	if (!held || !kbd.on || !ui_connected() || !ui_down(&kbd, held->region)) {
		held = NULL;
		return;
	}
	bool ok = held_acts ? type_stroke(held_stroke) : type_key(held->key);
	held_acts = true;
	held_timer = ok ? ui_timer(1.0 / 12, repeat, NULL) : 0;
}

// Notices that a key goes down or up: a panel is drawn again then.
static void
watch_held(void)
{
	const struct place *pl = kbd.down[0] ? place_find(kbd.down) : NULL;
	pl = pl && pl->key->repeats ? pl : NULL;
	if (pl != held) {
		ui_timer_stop(&held_timer);
		held = pl;
		held_acts = false;
		held_timer = pl ? ui_timer(0.5, repeat, NULL) : 0;
	}
}

static void
click(struct panel *p, const char *region, double x, double y)
{
	(void)p;
	(void)x;
	(void)y;
	const struct place *pl = place_find(region);
	bool done = pl && pl == held && held_acts;
	held = NULL;
	ui_timer_stop(&held_timer);
	if (!strcmp(region, "hide")) {
		keyboard_toggle();
	} else if (pl && !done) {
		press(pl->key);
	}
}

/*
 * Drawing.
 */

static void
draw_key(struct panel *p, cairo_t *cr, const struct place *pl)
{
	const struct key *k = pl->key;
	bool hot = ui_hot(p, pl->region), down = ui_down(p, pl->region);
	bool on = (k->deed == SHIFT && shift) || (k->deed == CTRL && ctrl);
	bool types = k->deed == TYPE && is_char(k->sym);
	double w = k->w - GAP, h = ROW - GAP, cx = pl->x + w / 2, cy = pl->y + h / 2;
	uint32_t ground = down ? UI_RING : on ? UI_ACCENT : hot ? UI_TILE_HOT : UI_TILE;
	cairo_save(cr);
	if (down) {
		cairo_translate(cr, cx, cy);
		cairo_scale(cr, 0.95, 0.95);
		cairo_translate(cr, -cx, -cy);
	}
	ui_box(cr, pl->x, pl->y, w, h, 12, ground, types || hot || down || on ? 1 : 0.6);
	if (k->icon || k->deed == SHIFT) {
		ui_icon(cr, k->icon ? k->icon : shift == SHIFT_LOCKED ? "caps" : "shift", cx, cy, 28, UI_TEXT, 1);
	} else if (k->text) {
		ui_text_mid(cr, k->text, pl->x, cy, w, (struct ui_text){.size = 17, .align = UI_CENTER});
	} else {
		// Signs are small in every font.
		char c[8];
		xkb_keysym_to_utf8(key_sym(k), c, sizeof(c));
		ui_text_mid(cr, c, pl->x, cy, w, (struct ui_text){.size = g_ascii_isalnum(c[0]) ? 26 : 31, .align = UI_CENTER});
	}
	if (hot || down) {
		ui_ring(cr, pl->x, pl->y, w, h, 12);
	}
	cairo_restore(cr);
}

// The text in front of the cursor, so that nobody has to look up at the window after every word. It ends at the cursor,
// also when it turns out a little narrower than measured, and fades out where it is cut.
static void
draw_text(cairo_t *cr)
{
	const double cy = (BAR + HEIGHT) / 2;
	const struct ui_text style = {.size = 17, .weight = 400, .rgb = UI_TEXT2, .align = UI_RIGHT};
	const char *s = now.before;
	double have = ui_text_width(s, style);
	while (have > TEXT_W && *s) {
		// At least so many characters are too many.
		for (int n = (int)((have - TEXT_W) / 34) + 1; n > 0 && *s; n--) {
			s = g_utf8_next_char(s);
		}
		have = ui_text_width(s, style);
	}
	cairo_pattern_t *fade = cairo_pattern_create_linear(TEXT_X, 0, TEXT_X + 32, 0);
	cairo_pattern_add_color_stop_rgba(fade, 0, 0, 0, 0, s > now.before ? 0 : 1);
	cairo_pattern_add_color_stop_rgba(fade, 1, 0, 0, 0, 1);
	cairo_save(cr);
	cairo_rectangle(cr, TEXT_X - 8, BAR, TEXT_W + 16, HEIGHT - BAR);
	cairo_clip(cr);
	cairo_push_group(cr);
	ui_text_mid(cr, s, TEXT_X - 8, cy, have + 8, style);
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
	ui_region(p, "move", UI_MOVES, cx - 120, BAR, 240, HEIGHT - BAR);
	ui_box(cr, cx - 72, cy - 18, 144, 36, 18, hot ? UI_TILE_HOT : UI_TILE, hot ? 1 : 0.5);
	ui_box(cr, cx - 24, cy - 2.5, 48, 5, 2.5, UI_TEXT, 0.9);
	if (hot) {
		ui_ring(cr, cx - 72, cy - 18, 144, 36, 18);
	}
	ui_round_button(p, cr, "hide", "keyboard-hide", WIDTH - PAD - GAP / 2 - 20, cy, 40, 72, HEIGHT - BAR, 0);
	ui_tip(p, "hide", T("Put away", "收起"));
}

static void
draw(struct panel *p, cairo_t *cr)
{
	double x0, y0, x1, y1;
	cairo_clip_extents(cr, &x0, &y0, &x1, &y1);
	ui_region(p, "plate", UI_AREA, 0, 0, WIDTH, HEIGHT);
	// The dock is often right behind it and must not shine through between the keys.
	ui_box(cr, 0, 0, WIDTH, HEIGHT, 28, UI_PLATE, 1);
	ui_plate(cr, 0, 0, WIDTH, HEIGHT, 28);
	for (int i = 0; i < nplaces[layer]; i++) {
		const struct place *pl = &places[layer][i];
		ui_region(p, pl->region, UI_BUTTON, pl->hx, pl->hy, pl->hw, pl->hh);
		// Most of them have not changed: another key is looked at.
		if (pl->x < x1 && pl->x + pl->key->w > x0 && pl->y < y1 && pl->y + ROW > y0) {
			draw_key(p, cr, pl);
		}
	}
	draw_bar(p, cr);
	if (now.active && now.tells && y1 > BAR && x0 < TEXT_X + TEXT_W + 8) {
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
	make_keymap();
	panel_add(&kbd);
	if (getenv("WAYLAND_DISPLAY")) {
		connect_compositor(NULL);
	} else {
		fprintf(stderr, "psl-shell: WAYLAND_DISPLAY is not set, the keyboard cannot type\n");
	}
}

// keyboard: brings it up or puts it away. type <text>: types this, for tests; one space between two words.
static bool
command(int argc, char **argv)
{
	if (argc == 1 && !strcmp(argv[0], "keyboard")) {
		keyboard_toggle();
		return true;
	}
	if (strcmp(argv[0], "type") != 0) {
		return false;
	}
	for (int i = 1; i < argc; i++) {
		if (i > 1) {
			add_stroke((struct stroke){.sym = ' '});
		}
		for (const char *c = argv[i]; *c; c = g_utf8_next_char(c)) {
			gunichar u = g_utf8_get_char_validated(c, -1);
			if (u >= 0x110000) {
				break; // not UTF-8
			}
			add_stroke((struct stroke){.sym = u == '\n' ? XKB_KEY_Return : xkb_utf32_to_keysym(u)});
		}
	}
	send_strokes();
	return true;
}

static void
shots(const char *dir)
{
	lay_out_all();
	now = (struct field){.active = true, .tells = true};
	copy_str(now.before, sizeof(now.before),
	         T("The train to the coast leaves at half past seven", "明天早上七点半的火车去海边"));
	ui_shot(&kbd, dir, "", "key:g", NULL);
	ui_shot(&kbd, dir, "-pressed", "key:h", "key:h");
	ui_shot(&kbd, dir, "-move", "move", NULL);
	shift = SHIFT_ONCE;
	ui_shot(&kbd, dir, "-shift", "key:shift", NULL);
	shift = SHIFT_LOCKED;
	ui_shot(&kbd, dir, "-caps", "hide", NULL);
	shift = SHIFT_OFF;
	now = (struct field){0};
	layer = SIGNS;
	ctrl = true;
	ui_shot(&kbd, dir, "-signs", "key:slash", NULL);
	ctrl = false;
	layer = DIGITS;
	ui_shot(&kbd, dir, "-digits", "key:5", NULL);
	layer = LETTERS;
}

const struct part part_keyboard = {.name = "keyboard", .start = start, .changed = changed, .command = command,
                                   .shots = shots};
