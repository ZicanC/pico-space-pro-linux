// SPDX-License-Identifier: BSL-1.0
/*
 * typing.c - what is typed, on the keyboard on the screen (keyboard.c) or on a real one (candidates.c), on its way to the
 * application (desktop/docs/05-shell.md 9.8).
 *
 * For this psl-shell is a client of the Wayland compositor. Text goes into the focused text field through
 * zwp_input_method_v2, which also tells when such a field is entered and left. What is not text, and everything for a
 * terminal or a window without such a field, is pressed on the keys of a zwp_virtual_keyboard_v1 with a US keymap.
 *
 * When letters are pinyin, every stroke is first a question to psl-pinyin (pinyin.c), one after the other in the order in
 * which they were typed. What it has decided goes the same way as everything else.
 *
 * What is typed is never written to a log.
 */
#define _GNU_SOURCE
#include "sway.h"
#include "typing.h"

#include "input-method-unstable-v2-client-protocol.h"
#include "virtual-keyboard-unstable-v1-client-protocol.h"

#include <errno.h>
#include <glib.h>
#include <math.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#include <wayland-client.h>

#define NO_CHINESE T("Chinese input is not installed (librime)", "没有安装中文输入（librime）")

struct field typing_field;
char typing_window[32];
long typing_con;
static struct field next; // what the events say; it counts when "done" comes
static bool entered;      // there was an "activate" since the last "done"

static struct // the input method has been given back and taken again: the application says once more what it says about its field
{
	bool on;     // its answer is not here yet
	bool left;   // there was a "deactivate" since the last "done"
	bool wanted; // to be done as soon as nothing is on its way
	double at;
	int timer;
} anew;

/*
 * Connection to the compositor.
 */

struct typing_wl typing_wl;
static struct
{
	struct wl_registry *registry;
	struct zwp_virtual_keyboard_v1 *keys; // US
	struct zwp_virtual_keyboard_v1 *made; // its keys are the characters that were needed last
	struct zwp_input_method_manager_v2 *text_manager;
	uint32_t names[5]; // of what is used, in the registry
	int nnames;
	bool over;         // one of them went away
	int retry;         // timer

	struct wl_callback *check; // comes when the compositor has said that there is another input method, if there is one
	bool usable;               // there is none
	uint32_t serial;          // how many "done" have come
	struct wl_callback *echo; // comes when the compositor reads the text that was sent last
	uint32_t echo_serial;     // the serial it was sent with
	int echo_count;           // and how many strokes it was
} wl;

static struct xkb_keymap *keymap;
static int keymap_fd = -1;
static uint32_t keymap_size, mod_shift, mod_ctrl;

static void on_compositor(int fd, short revents, void *data);

void
typing_flush(void)
{
	if (!typing_wl.display) {
		return;
	}
	// What does not fit into the socket goes out when there is room again. A broken connection shows when it is read.
	bool full = wl_display_flush(typing_wl.display) < 0 && errno == EAGAIN;
	ui_watch(wl_display_get_fd(typing_wl.display), full ? POLLIN | POLLOUT : POLLIN, on_compositor, NULL);
}

/*
 * Strokes. typed[] is what the user has done, in this order, and nobody has decided about yet; strokes[] is what has become
 * of it, on its way to the application.
 */

struct stroke
{
	enum
	{
		KEY,       // of the keyboard on the screen, or a character
		REAL_KEY,  // n: time, number of the key (evdev)
		REAL_MODS, // n: as wl_keyboard.modifiers says them
		LANGUAGE,  // n: as in typing_language()
		ASIDE,     // the other language for the moment
		PICK,      // n: a word, and what the words were like then
		PAGE,      // n: from, how many, what the words were like then
		TURN,      // n: 0 back, 1 forth
	} what;
	xkb_keysym_t sym;
	bool shift, ctrl; // held with it. Shift that sym needs by itself, as "A" does, is not said here
	bool released;    // a real key; otherwise it is pressed
	bool again;       // it is held down since there was pinyin
	bool plain;       // not for psl-pinyin
	uint32_t n[4];
};
#define STROKES 1100 // more than a command can hold
static struct stroke typed[STROKES], strokes[STROKES];
static int ntyped, nstrokes;

static void
add(struct stroke *queue, int *n, struct stroke s)
{
	if (*n < STROKES) {
		queue[(*n)++] = s;
	}
}

static void
take_off(struct stroke *queue, int *n, int count)
{
	*n -= count;
	memmove(queue, queue + count, (size_t)*n * sizeof(queue[0]));
}

static void
add_text(struct stroke *queue, int *n, const char *text)
{
	for (const char *c = text; *c; c = g_utf8_next_char(c)) {
		gunichar u = g_utf8_get_char_validated(c, -1);
		if (u >= 0x110000) {
			return; // not UTF-8
		}
		add(queue, n, (struct stroke){.sym = u == '\n' ? XKB_KEY_Return : xkb_utf32_to_keysym(u), .plain = true});
	}
}

bool
typing_is_char(xkb_keysym_t sym)
{
	uint32_t c = xkb_keysym_to_utf32(sym);
	return c >= ' ' && c != 0x7f;
}

/*
 * To the application.
 */

static struct preedit
{
	char text[sizeof(typing_words.preedit) + BAR_WORDS * (sizeof(typing_words.word[0]) + 4)];
	int cursor;
} shown, sent; // what the application shows of what is being composed, and what is on its way to it

// An application that is about to say something when text comes gets it with an old number. foot does not take it then, but keeps it until
// the next one, and then only the last: words were lost, or came with the next key, or the pinyin stayed behind the word. One cannot see
// that from here. So after a word nothing goes on before the application has said something (it does: its cursor has moved), and when it
// has, what is being composed is sent once more.
#define TAKEN 0.1 // s: or so long
#define NEWS 1.0  // s: what it says after that has nothing to do with the text
static struct
{
	bool wait; // there was a word
	int timer;
	double at; // the last text that had something new
	bool due;  // once more
	int left;  // so often at most
	bool last; // that was the last text
} taking;

static void not_taken(void *data);

static void
taken(void)
{
	ui_timer_stop(&taking.timer);
	taking.wait = taking.due = false;
	taking.left = 0;
}

static const struct own *own; // it all goes there, NULL: to the windows, or nowhere while keys_held()

bool
typing_words_behind(void)
{
	return own || sway_not_alone();
}

// The pinyin; also the words for a real keyboard where there is no small bar (candidates.c), in a dialog for instance.
static struct preedit
composed(void)
{
	struct preedit p = {.cursor = typing_words.cursor};
	const struct pinyin *w = typing_more.n ? &typing_more : &typing_words;
	copy_str(p.text, sizeof(p.text), typing_words.preedit);
	for (int i = 0; p.text[0] && typing_by_real() && typing_words_behind() && i < MIN(w->n, BAR_WORDS); i++) {
		size_t len = strlen(p.text);
		snprintf(p.text + len, sizeof(p.text) - len, "  %d%s", i + 1, w->word[i]);
	}
	return p;
}

// As much of it as concerns the application.
static struct preedit
composed_there(void)
{
	return keys_held() ? (struct preedit){0} : composed();
}

const char *
typing_composed(int *cursor)
{
	static struct preedit p;
	p = composed();
	*cursor = p.cursor;
	return p.text;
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
	return typing_wl.text && typing_field.active && s->what == KEY && !s->ctrl && typing_is_char(s->sym) &&
	       (typing_field.purpose != PURPOSE_TERMINAL || !find_key(s->sym, &code, &upper));
}

static uint32_t
now_ms(void)
{
	return (uint32_t)(uint64_t)(ui_now() * 1000);
}

static void
press(struct zwp_virtual_keyboard_v1 *keys, uint32_t code)
{
	zwp_virtual_keyboard_v1_key(keys, now_ms(), code, WL_KEYBOARD_KEY_STATE_PRESSED);
	zwp_virtual_keyboard_v1_key(keys, now_ms(), code, WL_KEYBOARD_KEY_STATE_RELEASED);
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
	if (mods) {
		zwp_virtual_keyboard_v1_modifiers(wl.keys, mods, 0, 0, 0);
	}
	press(wl.keys, code);
	if (mods) {
		zwp_virtual_keyboard_v1_modifiers(wl.keys, 0, 0, 0, 0);
	}
	return true;
}

// Text that is ready to be mapped, or -1.
static int
text_fd(const char *text, size_t size)
{
	int fd = memfd_create("psl-shell-keymap", MFD_CLOEXEC);
	if (fd >= 0 && write(fd, text, size) != (ssize_t)size) {
		close(fd);
		return -1;
	}
	return fd;
}

// Characters that the US keyboard does not have, for a window that takes nothing but keys: another keyboard has them where
// the digits and letters are. Returns how many of the strokes that were.
static int
press_made(const struct stroke *s, int n)
{
	static const uint32_t codes[] = {2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 30, 31, 32, 33,
	                                 34, 35, 36, 37, 38, 44, 45, 46, 47, 48, 49, 50}; // evdev
	uint32_t code;
	bool upper;
	int count = 0;
	while (count < MIN(n, (int)G_N_ELEMENTS(codes)) && s[count].what == KEY && !s[count].ctrl && typing_is_char(s[count].sym) &&
	       !find_key(s[count].sym, &code, &upper)) {
		count++;
	}
	char *map = NULL;
	size_t size = 0;
	FILE *f = count && wl.keys ? open_memstream(&map, &size) : NULL;
	if (!f) {
		return 0;
	}
	fputs("xkb_keymap {\nxkb_keycodes \"made\" { minimum = 8; maximum = 255;\n", f);
	for (int i = 0; i < count; i++) {
		fprintf(f, "<K%d> = %u;\n", i, codes[i] + 8);
	}
	fputs("};\nxkb_types \"made\" { include \"complete\" };\nxkb_compatibility \"made\" { include \"complete\" };\n"
	      "xkb_symbols \"made\" {\n", f);
	for (int i = 0; i < count; i++) {
		char name[64];
		xkb_keysym_get_name(s[i].sym, name, sizeof(name));
		fprintf(f, "key <K%d> { [ %s ] };\n", i, name);
	}
	fputs("};\n};\n", f);
	fclose(f);
	int fd = map ? text_fd(map, size + 1) : -1;
	free(map);
	if (fd < 0) {
		return 0;
	}
	if (!wl.made) {
		wl.made = zwp_virtual_keyboard_manager_v1_create_virtual_keyboard(typing_wl.keys_manager, typing_wl.seat);
	}
	zwp_virtual_keyboard_v1_keymap(wl.made, WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1, fd, (uint32_t)size + 1);
	close(fd);
	for (int i = 0; i < count; i++) {
		press(wl.made, codes[i]);
	}
	// The application gets the US keymap again when something changes on that keyboard.
	zwp_virtual_keyboard_v1_modifiers(wl.keys, mod_shift, 0, 0, 0);
	zwp_virtual_keyboard_v1_modifiers(wl.keys, 0, 0, 0, 0);
	return count;
}

static void on_echo(void *data, struct wl_callback *cb, uint32_t unused);
static const struct wl_callback_listener echo_events = {.done = on_echo};

// A key that is something to psl-pinyin, if only that the key before it was not the last one.
static bool
concerns_pinyin(const struct stroke *s)
{
	xkb_keysym_t sym = s->sym;
	bool key = typing_is_char(sym) || sym == XKB_KEY_BackSpace || sym == XKB_KEY_Tab || sym == XKB_KEY_Return ||
	           sym == XKB_KEY_Escape || sym == XKB_KEY_Delete || (sym >= XKB_KEY_Home && sym <= XKB_KEY_End);
	return key && !s->released && !s->ctrl;
}

// Sends the first strokes, as many as are text, and when nothing is behind them also what is being composed: every commit
// takes the place of all that was shown of it before. again: only what it shows already.
static void
send_text(bool again)
{
	char text[1024] = "";
	size_t len = 0;
	int n = 0;
	while (!again && n < nstrokes && len + 8 <= sizeof(text) && goes_as_text(&strokes[n])) {
		len += (size_t)xkb_keysym_to_utf8(strokes[n++].sym, text + len, sizeof(text) - len) - 1;
	}
	wl.echo = wl_display_sync(typing_wl.display);
	wl_callback_add_listener(wl.echo, &echo_events, NULL);
	wl.echo_serial = wl.serial;
	wl.echo_count = n;
	sent = again ? shown : n == nstrokes ? composed_there() : (struct preedit){0};
	taking.due = false;
	taking.left = again ? taking.left - 1 : 3;
	taking.last = again;
	taking.at = again ? taking.at : ui_now();
	if (len) {
		taking.wait = true;
		ui_timer_stop(&taking.timer);
		taking.timer = ui_timer(TAKEN, not_taken, NULL);
		zwp_input_method_v2_commit_string(typing_wl.text, text);
	}
	if (sent.text[0]) {
		zwp_input_method_v2_set_preedit_string(typing_wl.text, sent.text, sent.cursor, sent.cursor);
	}
	zwp_input_method_v2_commit(typing_wl.text, wl.serial);
	if (again && !sent.text[0]) {
		zwp_input_method_v2_commit(typing_wl.text, wl.serial); // the first one may have brought pinyin that was kept as well
	}
}

// The shell keeps them for itself.
static void
take_strokes(void)
{
	while (own && nstrokes) {
		const struct stroke s = strokes[0];
		take_off(strokes, &nstrokes, 1);
		if ((s.what != KEY && s.what != REAL_KEY) || s.released) {
			continue;
		}
		if (s.what == REAL_KEY) {
			real_taken(s.n[1], s.sym, s.shift, false);
		}
		own->key(s.sym, s.shift, s.ctrl); // this may have been the last one
	}
}

static void
send_strokes(void)
{
	int done = 0, lost = 0;
	take_strokes();
	if (taking.due && !wl.echo && !anew.on && typing_wl.text && typing_field.active) {
		send_text(true);
	}
	while (done < nstrokes && !wl.echo && !anew.on && !taking.wait) {
		const struct stroke *s = &strokes[done];
		int made;
		// A key for the pinyin only goes on when there is none. What the application still shows of it has to go first.
		if (goes_as_text(s) || (shown.text[0] && concerns_pinyin(s))) {
			take_off(strokes, &nstrokes, done);
			done = 0;
			send_text(false);
		} else if (s->what == REAL_KEY) {
			if (!s->released && !(s->sym >= XKB_KEY_Shift_L && s->sym <= XKB_KEY_Hyper_R)) {
				real_left(); // the key may close the window. The words come back with the next key that is for them
			}
			real_send_key(s->n[0], s->n[1], !s->released);
			done++;
		} else if (s->what == REAL_MODS) {
			real_send_mods(s->n);
			done++;
		} else if (press_key(s)) {
			done++;
		} else if ((made = press_made(s, nstrokes - done)) > 0) {
			done += made;
		} else {
			lost++;
			done++;
		}
	}
	take_off(strokes, &nstrokes, done);
	if (lost) {
		fprintf(stderr, "psl-shell: %d characters or keys could not be typed\n", lost);
	}
	const struct preedit now = composed_there();
	bool differs = strcmp(shown.text, now.text) != 0 || (shown.text[0] && shown.cursor != now.cursor);
	if (differs && !nstrokes && !wl.echo && !anew.on && typing_wl.text && typing_field.active) {
		send_text(false);
	}
}

/*
 * Chinese
 */

struct pinyin typing_words, typing_more;
static uint32_t state; // of typing_words: another number whenever they change
static enum
{
	NOTHING, // is being asked
	STROKE,  // whether the first stroke is for psl-pinyin
	WORD,    // the first stroke takes a word
	SETTLE,  // the pinyin is to become text, because the first stroke comes behind it or the language has changed
	FURTHER, // words
	FIRST,   // back to the first words
	CLEAR,
	VOID,    // something that has been dropped since
} question;
static bool stale;     // psl-pinyin still has what has been dropped here
static bool elsewhere; // it would answer with other words than the first ones
static bool passed;    // the language was another one: it has not seen what was typed last
static int settling;   // so many questions have been for that
static bool by_real;   // the last key was a real one: the words are in the small bar
static int turned[100], nturned; // the pages before the one in the small bar: their first words
static bool waits;     // for psl-pinyin, for some time already
static int wait_timer;
static char composed_in[32]; // the window that has been typed into

static enum { AS_SET, CHINESE, ENGLISH } here; // in this field, whatever the setting says
static bool aside;                             // English for the moment

enum // hints of a field
{
	HINT_HIDDEN = 0x40,
	HINT_SENSITIVE = 0x80,
	HINT_LATIN = 0x100,
};

static bool
secret(const struct field *f)
{
	return f->purpose == PURPOSE_PASSWORD || f->purpose == PURPOSE_PIN || (f->hint & (HINT_HIDDEN | HINT_SENSITIVE));
}

bool
typing_for_own(void)
{
	return own && own->composing;
}

bool
typing_secret(void)
{
	return keys_held() ? !typing_for_own() : secret(&typing_field);
}

// A field for something that is not Chinese: an address, a number, a command. Its language is its own.
static bool
special(void)
{
	const struct field *f = &typing_field;
	return !own && f->active && ((f->purpose != PURPOSE_NORMAL && f->purpose != PURPOSE_NAME) || (f->hint & HINT_LATIN));
}

// The language of this field, whatever it is for the moment.
static bool
chinese(void)
{
	if (!pinyin_there() || typing_secret()) {
		return false;
	}
	if (here != AS_SET || special()) {
		return here == CHINESE;
	}
	return !strcmp(settings.typing, "zh") || (strcmp(settings.typing, "en") != 0 && ui_chinese());
}

bool
typing_chinese(void)
{
	return chinese() && !aside;
}

bool
typing_waits(void)
{
	return waits;
}

bool
typing_by_real(void)
{
	return by_real;
}

static void
set_words(const struct pinyin *p)
{
	typing_words = p ? *p : (struct pinyin){0};
	typing_more.n = nturned = 0;
	state++;
	if (!typing_words.input[0]) {
		settling = 0;
	}
}

static void
tell_own(void)
{
	if (typing_for_own()) {
		own->composing();
	}
}

static void
words_changed(void)
{
	keyboard_words();
	real_words();
	tell_own();
}

static void
ask(int what, const char *line)
{
	question = what;
	pinyin_ask(line);
}

// Before a question about a key or a word: false when something else has to be answered first.
static bool
can_ask(void)
{
	if (question == NOTHING && stale) {
		ask(CLEAR, "clear");
	} else if (question == NOTHING && passed && !typing_words.input[0]) {
		passed = false;
		ask(FIRST, "key VoidSymbol");
	} else if (question == NOTHING && elsewhere) {
		ask(FIRST, "words 0 9");
	}
	return question == NOTHING;
}

static void
ask_key(xkb_keysym_t sym, bool shift)
{
	char name[64], line[80];
	if (can_ask()) {
		xkb_keysym_get_name(sym, name, sizeof(name));
		snprintf(line, sizeof(line), "key %s%s", name, shift ? " shift" : "");
		ask(STROKE, line);
	}
}

static void
ask_word(int what, int n)
{
	char line[32];
	if (can_ask()) {
		snprintf(line, sizeof(line), "pick %d", n);
		ask(what, line);
	}
}

static void
ask_further(int from, int n)
{
	char line[48];
	if (question == NOTHING) {
		snprintf(line, sizeof(line), "words %d %d", from, n);
		ask(FURTHER, line);
	}
}

// The most likely word of those that can be seen.
static int
first_word(void)
{
	return by_real && typing_more.n ? typing_more.from : 0;
}

// The pinyin becomes text: the first word, as often as something is left, or the letters as they are.
static void
settle(bool letters)
{
	if (++settling > 100) {
		ask(CLEAR, "clear"); // it does not come to an end
	} else if (letters || !typing_words.n) {
		if (can_ask()) {
			ask(SETTLE, "key Return");
		}
	} else {
		ask_word(SETTLE, first_word());
	}
}

enum fate // of a stroke
{
	WAITS,   // for an answer
	DONE,
	GOES_ON, // to the application
};

// So many of the words the user of a real keyboard sees, and can take by their numbers.
static int
words_in_view(void)
{
	return typing_words_behind() ? MIN((typing_more.n ? &typing_more : &typing_words)->n, BAR_WORDS) : real_shows();
}

// Other words in the small bar: those that had no room, or the page before.
static enum fate
turn(int by)
{
	const struct pinyin *p = typing_more.n ? &typing_more : &typing_words;
	int from = first_word(), behind = from + words_in_view();
	if (question != NOTHING) {
		return WAITS;
	}
	if (by > 0 && (behind < p->from + p->n || p->more) && nturned < (int)G_N_ELEMENTS(turned)) {
		turned[nturned++] = from;
		ask_further(behind, BAR_WORDS);
		return WAITS;
	}
	if (by < 0 && nturned > 0 && turned[--nturned] > 0) {
		ask_further(turned[nturned], BAR_WORDS);
		return WAITS;
	}
	if (by < 0) {
		typing_more.n = 0;
	}
	real_words(); // also when there are no others: the bar may have gone before a key for the application
	tell_own();
	return DONE;
}

// A key while there is pinyin
static enum fate
judge_in_pinyin(const struct stroke *s)
{
	bool real = s->what == REAL_KEY;
	xkb_keysym_t sym = s->sym;
	int number = sym >= '1' && sym <= '9' ? (int)(sym - '1') : sym == '0' ? 9 : -1;
	if (s->plain || sym == XKB_KEY_Tab) { // psl-pinyin would hand Tab back, but it is not where the user is in the words
		settle(false);
	} else if (sym == XKB_KEY_Up || sym == XKB_KEY_Page_Up || (real && sym == '-')) {
		return real ? turn(-1) : DONE;
	} else if (sym == XKB_KEY_Down || sym == XKB_KEY_Page_Down || (real && sym == '=')) {
		return real ? turn(1) : DONE;
	} else if (real && number >= 0) {
		if (number >= words_in_view()) {
			real_words();
			return DONE;
		}
		ask_word(WORD, first_word() + number);
	} else if (sym == ' ' && typing_words.n) {
		ask_word(WORD, first_word());
	} else if (sym == ' ') {
		ask_key(XKB_KEY_Return, false);
	} else if (number >= 0 || sym == '-' || sym == '=') {
		settle(false); // on the screen the words have no numbers, and these keys are for what they say
	} else if (first_word() && typing_is_char(sym) && sym != '\'' && !(sym >= 'a' && sym <= 'z')) {
		settle(false); // psl-pinyin would do that with another first word
	} else {
		ask_key(sym, s->shift && !typing_is_char(sym));
	}
	return WAITS;
}

void
typing_say(bool zh)
{
	toast(zh ? T("Typing Chinese", "打中文") : T("Typing English", "打英文"));
}

static void
change_language(int want)
{
	if (!pinyin_there()) {
		toast(NO_CHINESE);
		return;
	}
	if (typing_secret()) {
		toast(T("Passwords are typed in English", "密码只能用英文打"));
		return;
	}
	bool zh = want < 0 ? !typing_chinese() : want;
	aside = false;
	if (zh != chinese() && special()) {
		here = zh ? CHINESE : ENGLISH;
	} else if (zh != chinese()) {
		copy_str(settings.typing, sizeof(settings.typing), zh ? "zh" : "en");
		settings_changed();
	}
	if (!keyboard_on()) { // its key says it as well
		typing_say(zh);
	}
}

static void
change_aside(void)
{
	if (chinese()) {
		aside = !aside;
		real_aside(!aside);
	}
}

static enum fate
judge(const struct stroke *s)
{
	bool pinyin = typing_words.input[0];
	switch (s->what) {
	case KEY:
	case REAL_KEY:
		if (!typing_chinese() || !concerns_pinyin(s)) {
			return GOES_ON;
		}
		if (pinyin) {
			return judge_in_pinyin(s);
		}
		if (s->plain || s->again) {
			return s->again ? DONE : GOES_ON; // held until nothing was left, it leaves the text alone
		}
		ask_key(s->sym, s->shift && !typing_is_char(s->sym));
		return WAITS;
	case REAL_MODS: return GOES_ON;
	case LANGUAGE: passed = true; change_language((int)s->n[0]); return DONE;
	case ASIDE: passed = true; change_aside(); return DONE;
	case PICK:
		if (!pinyin || s->n[1] != state) {
			return DONE; // that word is not there any more
		}
		ask_word(WORD, (int)s->n[0]);
		return WAITS;
	case PAGE:
		if (!pinyin || s->n[2] != state) {
			return DONE;
		}
		ask_further((int)s->n[0], (int)s->n[1]);
		return WAITS;
	case TURN: return pinyin ? turn(s->n[0] ? 1 : -1) : DONE;
	}
	return DONE;
}

static void
next_stroke(void)
{
	take_off(typed, &ntyped, 1);
}

// Decides about what has been typed, as far as that is possible without another answer.
static void
interpret(void)
{
	if (question != NOTHING && !pinyin_ready() && !typing_chinese()) {
		question = VOID; // in English nobody waits for psl-pinyin to get ready
		stale = true;
	}
	while (question == NOTHING || question == VOID) {
		if (typing_words.input[0] && !typing_chinese()) {
			settle(true);
			return;
		}
		if (!ntyped) {
			return;
		}
		struct stroke s = typed[0];
		enum fate fate = judge(&s);
		if (fate == WAITS) {
			return;
		}
		if (fate == GOES_ON) {
			add(strokes, &nstrokes, s);
		}
		next_stroke();
	}
}

static void
waited(void *data)
{
	(void)data;
	wait_timer = 0;
	waits = true;
	words_changed();
	typing_flush();
}

static void
watch_waiting(void)
{
	bool waiting = ntyped && question != NOTHING && !pinyin_ready();
	if (waiting && !waits && !wait_timer) {
		wait_timer = ui_timer(0.5, waited, NULL);
	} else if (!waiting) {
		ui_timer_stop(&wait_timer);
		if (waits) {
			waits = false;
			words_changed();
		}
	}
}

static void
tell_language(void)
{
	static int told = -1;
	int now = pinyin_there() | typing_secret() << 1 | typing_chinese() << 2;
	if (now != told) {
		told = now;
		keyboard_language();
	}
}

static void look_when_quiet(void);

// Whether the compositor has said more than has been taken in. There may be keys among it, that nobody else gets.
static bool reading;

static bool
unread(void)
{
	struct pollfd p = {.fd = typing_wl.display ? wl_display_get_fd(typing_wl.display) : -1, .events = POLLIN};
	return reading || poll(&p, 1, 0) > 0;
}

// Everything goes on as far as it can. To be called after every change.
static void
pump(void)
{
	static bool behind; // the words stand behind the pinyin
	if (behind != typing_words_behind()) {
		behind = !behind;
		real_words();
	}
	interpret();
	send_strokes();
	// The real keyboard is not given back before all it has typed is on its way, or the next key would overtake that.
	static bool words;
	bool were = words;
	words = status.has_keyboard && (typing_window[0] || own) && chinese();
	if (words && !were) {
		pinyin_start();
	}
	real_fit((words || keys_held()) && wl.usable,
	         unread() || ntyped || (typing_words.input[0] && !typing_chinese()) || nstrokes || wl.echo || taking.wait || anew.on);
	watch_waiting();
	tell_language();
	look_when_quiet();
	typing_flush();
}

// psl-pinyin has ended in the middle of it. The letters are typed as they are; the next question starts it again.
static void
give_up(void)
{
	if (typing_words.input[0] || ntyped) {
		toast(pinyin_there() ? T("Pinyin has failed. The letters are typed as they are.", "拼音出错了，字母已经原样打出来")
		                     : NO_CHINESE);
	}
	add_text(strokes, &nstrokes, typing_words.input);
	for (int i = 0; i < ntyped; i++) {
		typed[i].plain = true;
	}
	set_words(NULL);
	stale = elsewhere = false;
}

void
typing_answer(const struct pinyin *p)
{
	int asked = question;
	question = NOTHING;
	if (!p) {
		give_up();
		words_changed();
	} else if (asked == CLEAR) {
		stale = elsewhere = passed = false;
		set_words(NULL);
		words_changed();
	} else if (asked == FIRST) {
		elsewhere = false;
	} else if (asked == FURTHER) {
		typing_more = *p;
		nturned = p->n ? nturned : 0; // there are none, and the first ones are shown again
		elsewhere = true;
		next_stroke();
		keyboard_further();
		real_words();
		tell_own();
	} else if (asked != VOID) {
		add_text(strokes, &nstrokes, p->commit);
		set_words(p);
		if (asked == STROKE && !p->taken) {
			typed[0].plain = true;
		} else if (asked != SETTLE) {
			if (typed[0].what == REAL_KEY) {
				real_taken(typed[0].n[1], typed[0].sym, typed[0].shift, true);
			}
			next_stroke();
		}
		words_changed();
	}
	pump();
}

// What has not been decided is forgotten, but not what only had to wait behind it.
static void
forget(void)
{
	int n = 0;
	for (int i = 0; i < ntyped; i++) {
		const struct stroke *s = &typed[i];
		bool key = s->what == KEY || s->what == REAL_KEY;
		if (s->what == REAL_MODS || s->what == LANGUAGE || (key && (s->plain || !concerns_pinyin(s)))) {
			typed[n++] = *s;
		}
	}
	ntyped = n;
	question = question == NOTHING ? NOTHING : VOID;
	stale = true;
	set_words(NULL);
}

void
typing_drop(void)
{
	forget();
	words_changed();
	pump();
}

/*
 * What is typed.
 */

// The pinyin is for the window that it was typed into.
static void
look_at_window(void)
{
	const struct win *w = win_focused();
	const char *id = w ? w->id : "";
	if (strcmp(composed_in, id) != 0 && !keys_held()) {
		copy_str(composed_in, sizeof(composed_in), id);
		typing_drop();
	}
}

static void
type(struct stroke s)
{
	if (keys_held() && !own) {
		return; // it is for nobody
	}
	look_at_window();
	add(typed, &ntyped, s);
	pump();
}

bool
typing_key(xkb_keysym_t sym, bool shift, bool ctrl, bool again)
{
	struct stroke s = {.what = KEY, .sym = sym, .shift = shift, .ctrl = ctrl, .again = again};
	if (keys_held() && !own) {
		return false;
	}
	if (!own && !win_focused()) {
		toast(T("There is no window to type into", "没有可以打字的窗口"));
		return false;
	}
	if (!own && !wl.keys && !goes_as_text(&s)) {
		toast(T("Typing does not work: no connection to the applications", "现在不能打字：没有连上应用"));
		return false;
	}
	if (by_real) {
		by_real = false;
		real_words(); // the small bar goes, and before the key does: that may close the window
		tell_own();
	}
	type(s);
	return true;
}

void
typing_text(const char *text)
{
	if (own || !keys_held()) {
		add_text(typed, &ntyped, text);
		pump();
	}
}

// It changes behind what has been typed so far, but nobody who does not want Chinese waits for a psl-pinyin that is not ready.
static void
type_language(struct stroke s)
{
	if (ntyped && pinyin_ready()) {
		add(typed, &ntyped, s);
	} else {
		judge(&s);
	}
	pump();
}

void
typing_language(int want)
{
	type_language((struct stroke){.what = LANGUAGE, .n = {(uint32_t)want}});
}

void
typing_aside(void)
{
	type_language((struct stroke){.what = ASIDE});
}

void
typing_pick(int word)
{
	type((struct stroke){.what = PICK, .n = {(uint32_t)word, state}});
}

void
typing_page(int from, int n)
{
	by_real = false;
	type((struct stroke){.what = PAGE, .n = {(uint32_t)from, (uint32_t)n, state}});
}

void
typing_turn(int by)
{
	type((struct stroke){.what = TURN, .n = {by > 0}});
}

void
typing_real_key(uint32_t time, uint32_t code, bool released, xkb_keysym_t sym, bool shift, bool ctrl, bool again)
{
	if (!released && !by_real) {
		by_real = true;
		typing_more.n = nturned = 0; // a page of the list on the screen, which closes
		words_changed();
	}
	if (!released) {
		keyboard_real_key();
	}
	type((struct stroke){.what = REAL_KEY, .sym = sym, .shift = shift, .ctrl = ctrl, .released = released, .again = again,
	                     .n = {time, code}});
}

void
typing_real_mods(uint32_t depressed, uint32_t latched, uint32_t locked, uint32_t group)
{
	type((struct stroke){.what = REAL_MODS, .n = {depressed, latched, locked, group}});
}

static void
not_taken(void *data)
{
	(void)data;
	taking.timer = 0;
	taking.wait = false;
	pump();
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
		take_off(strokes, &nstrokes, wl.echo_count);
		shown = sent;
	} else {
		ui_timer_stop(&taking.timer);
		taking.wait = false;
		taking.due = taking.last && taking.left > 0;
	}
	// What the application says about it may be here too: only then does it go on (on_compositor()).
}

/*
 * The text field that has the focus.
 */

#define NEW_WINDOW 1.0 // s: psl-spaced tells of a new window when it comes up, and its application may have been quicker

static double entered_at; // when the application has entered its field
static double said_at;    // when the application has said something about its field by itself
static double moved_at;   // and that the cursor is somewhere else in the same text
static double con_at;     // when the keyboard has gone from a window to its dialog, or back

static void
leave_field(void)
{
	struct win *w = win_find(typing_window);
	if (w) {
		w->in_field = w != win_focused(); // else only the cursor has gone
	}
	keyboard_field_left();
	typing_window[0] = 0;
	said_at = moved_at = 0;
}

static void
enter_field(const char *win)
{
	copy_str(typing_window, sizeof(typing_window), win);
	keyboard_field_entered();
}

// Which one has the keyboard, the window itself or a dialog of it
static void
look_at_con(void)
{
	static char win[32];
	const struct win *w = win_focused();
	const struct sway_desk *d = w ? sway_desk_find(w->id) : NULL;
	const long con = d ? d->focus : 0;
	if (con && typing_con && con != typing_con && !strcmp(w->id, win)) {
		con_at = ui_now();
	}
	typing_con = con;
	copy_str(win, sizeof(win), w ? w->id : "");
}

static void
keep_secret(struct field *f)
{
	if (secret(f)) {
		f->tells = false;
		f->sum = 0;
		f->before[0] = 0;
	}
}

// Takes over what the events have said.
static void
field_update(void)
{
	const struct field old = typing_field;
	keep_secret(&next);
	if (typing_window[0] && (entered || !next.active)) {
		leave_field();
	}
	if (entered || !next.active) {
		shown = (struct preedit){0}; // the application has forgotten it
		taken();
	}
	typing_field = next;
	if (keys_held()) {
		entered = false;
		pump();
		return; // it matters when the keyboard is given back
	}
	// Some applications enter the field they are in once more, for instance when it is clicked. The pinyin stays then.
	bool same = old.active && next.active && next.hint == old.hint && next.purpose == old.purpose;
	if (next.active != old.active || (entered && !same)) {
		here = AS_SET;
		aside = false;
		typing_drop();
	} else if (entered) {
		real_words(); // the small bar has gone with the field
	}
	entered = false;
	const struct win *w = win_focused();
	if (typing_field.active && w && !typing_window[0]) {
		entered_at = ui_now();
		enter_field(w->id);
	} else if (typing_window[0] && typing_field.purpose != old.purpose) {
		keyboard_field_changed(true);
	}
	if (typing_field.active != old.active || typing_field.tells != old.tells || typing_field.empty != old.empty ||
	    strcmp(typing_field.before, old.before) != 0) {
		keyboard_field_changed(false);
	}
	pump();
}

/*
 * Was a click for the text field (9.8)? Nobody tells an input method where in its window a field is, so what the application
 * does with the click has to answer that. Often it says something about the field by itself. When it does not, it is asked: the
 * input method goes and comes back, and the application says once more what is in the field and where the cursor is. A click
 * into the field has moved the cursor then, one beside it has not.
 */

#define EARLY 0.03    // s: what the application or sway says may be here before what it follows from
#define SILENT 0.15   // after so long it says nothing by itself
#define LATE 0.3      // but it may enter the field until then
#define BUSY 0.05     // an answer that takes longer may be about the time before the click. So long it is not asked again either
#define ASKED_FOR 1.0 // so long after the click it is asked again when that happens
#define NO_ANSWER 1.0
#define NO_FIELD 0.2  // it has let go of the field and does not take it again

static struct
{
	char win[32]; // "": there is nothing to be found out
	double x, y, at;
	int timer;
	bool awake;     // the application has been asked since, and has answered
	bool too_early; // for the keyboard. Where the cursor is after it matters all the same: the next click is compared with that
} tapped;

// The window that has got the focus with a pinch: into it, or at its bar or a corner. Because of the focus its application enters the
// field again in which the cursor was: that is not what the user has pinched. The click into it comes when the hand opens. Mostly the
// application is quicker, but not when it is busy.
#define GIVEN 1.0 // s: so long it may take
static struct
{
	char win[32];
	double at;
	bool owed; // it will do so, and has not yet
} given;

static void judge_tap(void);

bool
typing_dialog_since(double at)
{
	return con_at >= at - EARLY;
}

// A keyboard that is there comes along into the other window.
void
typing_window_focused(const struct win *w, bool by_hand)
{
	copy_str(given.win, sizeof(given.win), by_hand && !keyboard_on() ? w->id : "");
	given.at = ui_now();
	given.owed = given.win[0] && w->in_field;
}

bool
typing_by_focus(void)
{
	return given.win[0] && !strcmp(typing_window, given.win) && ui_now() - given.at < GIVEN;
}

static void
tap_over(bool for_field)
{
	ui_timer_stop(&tapped.timer);
	if (tapped.win[0] && for_field && !tapped.too_early) {
		keyboard_tapped(tapped.win, tapped.x, tapped.y);
	}
	tapped.win[0] = 0;
}

static void
tap_waited(void *data)
{
	(void)data;
	tapped.timer = 0;
	judge_tap();
}

static void
judge_tap_at(double age)
{
	ui_timer_stop(&tapped.timer);
	tapped.timer = ui_timer(fmax(tapped.at + age - ui_now(), 0.001), tap_waited, NULL);
}

// What the application has said by itself, a moment ago or in the middle of being asked, is about the field that has the focus.
static void
said(void)
{
	said_at = ui_now();
	judge_tap();
}

// It has entered a field. When it does so late because of the focus, it looks at the click only now, and has the usual time for that.
static void
came_in(void)
{
	if (!given.owed || !typing_by_focus()) {
		said();
		return;
	}
	given.owed = false;
	if (tapped.at >= given.at) {
		given.win[0] = 0; // what it does next is because of the click
		tapped.at = ui_now();
	}
	judge_tap();
}

// Whether the place of the cursor is worth asking for
static bool
can_compare(void)
{
	return typing_window[0] && typing_field.active && typing_field.placed && typing_field.purpose != PURPOSE_TERMINAL &&
	       keyboard_comes();
}

// Nothing is on its way that belongs to this input method.
static bool
quiet(void)
{
	return typing_wl.text && wl.usable && !wl.check && !wl.echo && !taking.wait && !anew.on && !ntyped && !nstrokes &&
	       !typing_words.input[0] && !shown.text[0] && !keys_held() && !real_there();
}

static void not_answered(void *data);
static void take_text(void);

static void
ask_anew(void)
{
	zwp_input_method_v2_destroy(typing_wl.text);
	take_text();
	next = (struct field){0};
	entered = anew.left = anew.wanted = false;
	anew.on = true;
	anew.at = ui_now();
	ui_timer_stop(&anew.timer);
	anew.timer = ui_timer(NO_ANSWER, not_answered, NULL);
	typing_flush();
}

static void
judge_tap(void)
{
	const double age = ui_now() - tapped.at;
	const bool here = typing_field.active && !strcmp(typing_window, tapped.win);
	// The click was for a dialog, or for the window behind one: that is why the application enters its field once more. Whether it
	// was for the field too shows only where the cursor is.
	const bool dialog = typing_dialog_since(tapped.at);
	const double late = !strcmp(tapped.win, given.win) ? GIVEN : LATE;
	if (!tapped.win[0]) {
		return;
	}
	if (keyboard_on()) {
		tap_over(false);
	} else if (here && (dialog ? moved_at : said_at) >= tapped.at - EARLY) {
		tap_over(true);
	} else if (anew.on) {
		ui_timer_stop(&tapped.timer); // the answer goes on with it, or that there is none
	} else if (age < SILENT) {
		judge_tap_at(SILENT);
	} else if (here && !dialog && (typing_field.purpose == PURPOSE_TERMINAL || !typing_field.placed)) {
		tap_over(true); // it never says anything. All of such a window is one field
	} else if (here && can_compare() && age < ASKED_FOR) {
		if (quiet()) {
			ask_anew();
		} else {
			judge_tap_at(age + 0.05);
		}
	} else if (age < late) {
		judge_tap_at(late);
	} else {
		tap_over(false);
	}
}

static void
not_asked_any_more(void)
{
	ui_timer_stop(&anew.timer);
	anew.on = anew.left = anew.wanted = false;
}

static void
not_answered(void *data)
{
	(void)data;
	anew.timer = 0;
	not_asked_any_more();
	next = (struct field){0};
	entered = false;
	field_update(); // the field is gone. An application that has only been busy enters it again
	judge_tap();
}

// There is another text than before the click. GTK 3 does not tell when the application changes it, because of a button for
// instance, and the cursor stays in front of a new text, or behind the words that it was behind; a button that types moves it by
// one character. A click into another line of a longer text has other words in front of it, or finds an empty line.
static bool
changed_by_itself(const struct field *was, const struct field *now)
{
	const char *a = was->before, *b = now->before;
	while (*a && *a == *b) {
		a++;
		b++;
	}
	return now->placed && !now->empty && (now->cursor == 0 || g_utf8_strlen(a, -1) + g_utf8_strlen(b, -1) <= 1);
}

// "done", while the application is asked
static void
answered(void)
{
	const struct field was = typing_field;
	const struct win *w = win_focused();
	keep_secret(&next);
	bool same_text = next.placed && next.sum == was.sum && next.empty == was.empty;
	if (!next.active) {
		// First it lets go of the field. Before that it may say something that it has had in mind already.
		if (anew.left) {
			ui_timer_stop(&anew.timer);
			anew.timer = ui_timer(NO_FIELD, not_answered, NULL);
		}
		bool by_itself = !anew.left && same_text;
		anew.left = false;
		next = (struct field){0};
		if (by_itself) {
			said();
		}
		return;
	}
	const bool earlier = anew.at <= tapped.at; // it was asked before the click
	const bool quick = ui_now() - anew.at < BUSY;
	not_asked_any_more();
	if (!typing_window[0] || !w || strcmp(w->id, typing_window) != 0 || next.hint != was.hint || next.purpose != was.purpose) {
		field_update(); // another one has taken its place
		came_in();
		return;
	}
	entered = false;
	shown = (struct preedit){0};
	taken();
	typing_field = next;
	if (typing_field.empty != was.empty || strcmp(typing_field.before, was.before) != 0) {
		keyboard_field_changed(false);
	}
	bool moved = same_text ? next.cursor != was.cursor || next.anchor != was.anchor : !changed_by_itself(&was, &next);
	// An application that was busy reads the click and the question in one go, and GTK 3 answers before it looks at the click. It gets
	// to that in a moment, and what it says then would be lost with this input method. So only a second answer says no, and a quick one.
	if (moved && !earlier) {
		tap_over(true);
	} else if (tapped.awake && quick) {
		tap_over(false);
	} else if (tapped.win[0]) {
		tapped.awake = !earlier;
		judge_tap_at(ui_now() - tapped.at + BUSY);
	}
	pump();
}

void
typing_tapped_too_early(void)
{
	tapped.too_early = true;
}

void
typing_tapped(const char *win, double x, double y)
{
	tap_over(false);
	if (!strcmp(win, given.win) && !(given.owed && ui_now() - given.at < GIVEN)) {
		given.win[0] = 0;
	}
	if (!keyboard_on() && !keys_held()) {
		copy_str(tapped.win, sizeof(tapped.win), win);
		tapped.x = x;
		tapped.y = y;
		tapped.at = ui_now();
		tapped.awake = false;
		tapped.too_early = shell_front() != NULL; // the fingers had closed before the panel came up, or it would have closed
		taking.due = false; // nothing may make the application say something now that is not about the click
		taking.left = 0;
		judge_tap();
	}
}

void
typing_look(void)
{
	anew.wanted = true;
	pump();
}

static void
look_when_quiet(void)
{
	if (anew.wanted && (keyboard_on() || !can_compare())) {
		anew.wanted = false;
	} else if (anew.wanted && quiet()) {
		ask_anew();
	}
}

void
typing_changed(unsigned what)
{
	look_at_con();
	if ((what & CH_WINS) && !keys_held()) {
		const struct win *w = win_focused();
		// sway leaves the focus with a window that the user has minimised.
		if (typing_window[0] && !w) {
			leave_field();
		} else if (typing_field.active && w && !typing_window[0]) {
			enter_field(w->id);
		} else if (typing_field.active && w && strcmp(typing_window, w->id) != 0 && ui_now() - entered_at < NEW_WINDOW) {
			copy_str(typing_window, sizeof(typing_window), w->id);
			keyboard_in_new_window();
		}
		look_at_window();
	}
	pump();
}

/*
 * What is typed for the shell itself.
 */

static const struct own *owns[HOLDS];
static bool was_held;

// Whatever has been typed until now was not meant for what comes now.
void
typing_held(void)
{
	const struct own *now = owns[HOLD_PAD]              ? owns[HOLD_PAD]
	                        : keys_held_by(HOLD_MODE) ? NULL
	                        : owns[HOLD_FIELD]        ? owns[HOLD_FIELD]
	                                                  : owns[HOLD_LESSON];
	bool had = typing_for_own();
	if (now == own && keys_held() == was_held) {
		return;
	}
	was_held = keys_held();
	own = now;
	if (was_held) {
		tap_over(false);
	}
	if (was_held && typing_window[0]) {
		leave_field();
	}
	forget();
	ntyped = nstrokes = wl.echo_count = 0;
	here = AS_SET;
	aside = by_real = false;
	real_let_go();
	real_left(); // before the window loses the keyboard
	words_changed();
	if (was_held && !typing_for_own()) {
		keyboard_put_away();
	} else if (had != typing_for_own()) {
		keyboard_own(typing_for_own());
	}
	typing_changed(CH_WINS);
}

void
typing_own(enum hold who, const struct own *to)
{
	owns[who] = to;
	hold_keys(who, to);
	typing_held(); // one may have taken the place of another
}

const char *
typing_before(void)
{
	if (!typing_for_own()) {
		return typing_field.active && typing_field.tells ? typing_field.before : NULL;
	}
	const char *s = own->before();
	size_t len = strlen(s), room = sizeof(typing_field.before) - 1;
	for (s += len > room ? len - room : 0; ((unsigned char)*s & 0xc0) == 0x80; s++) {
	}
	return s;
}

bool
typing_taken(void)
{
	return wl.usable;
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
	anew.left = true;
	real_left(); // at once: the window may be about to go
	typing_flush();
}

static void
on_surrounding_text(void *data, struct zwp_input_method_v2 *im, const char *text, uint32_t cursor, uint32_t anchor)
{
	(void)data;
	(void)im;
	size_t end = strlen(text);
	next.tells = next.placed = true;
	next.cursor = cursor;
	next.anchor = anchor;
	next.empty = !end;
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
	if (anew.on) {
		answered();
		return;
	}
	const struct field old = typing_field, *now = &typing_field;
	bool came = entered;
	anew.left = false;
	if (!wl.echo) {
		ui_timer_stop(&taking.timer);
		taking.wait = false;
		taking.due = taking.due || (taking.left > 0 && ui_now() - taking.at < NEWS);
	}
	field_update();
	// A click into a field leaves its text alone. When that is another one, a button beside the field may have done it.
	const bool same_text = now->sum == old.sum && now->empty == old.empty;
	if (now->active && !came && same_text && (now->cursor != old.cursor || now->anchor != old.anchor)) {
		moved_at = ui_now();
	}
	if (now->active && came) {
		came_in();
	} else if (now->active && same_text) {
		said();
	}
}

static void set_up(void *data);

static void
on_check(void *data, struct wl_callback *cb, uint32_t unused)
{
	(void)data;
	(void)unused;
	wl_callback_destroy(cb);
	wl.check = NULL;
	wl.usable = typing_wl.text;
	pump();
}

static const struct wl_callback_listener check_events = {.done = on_check};

static void
on_unavailable(void *data, struct zwp_input_method_v2 *im)
{
	(void)data;
	static bool said;
	wl.usable = false;
	if (!said) {
		fprintf(stderr, "psl-shell: another input method is running: the keyboard does not come up by itself\n");
		said = true;
	}
	real_lost();
	zwp_input_method_v2_destroy(im);
	typing_wl.text = NULL;
	not_asked_any_more();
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

static void
take_text(void)
{
	wl.serial = 0;
	typing_wl.text = zwp_input_method_manager_v2_get_input_method(wl.text_manager, typing_wl.seat);
	zwp_input_method_v2_add_listener(typing_wl.text, &text_events, NULL);
}

// Makes what can be made from the globals that are known. The keyboard is made long before it is needed: applications
// see that there is one and have the time to listen to it.
static void
set_up(void *data)
{
	(void)data;
	ui_timer_stop(&wl.retry);
	if (typing_wl.seat && typing_wl.keys_manager && !wl.keys && keymap) {
		wl.keys = zwp_virtual_keyboard_manager_v1_create_virtual_keyboard(typing_wl.keys_manager, typing_wl.seat);
		zwp_virtual_keyboard_v1_keymap(wl.keys, WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1, keymap_fd, keymap_size);
	}
	if (typing_wl.seat && wl.text_manager && !typing_wl.text) {
		take_text();
		if (!wl.check) {
			wl.check = wl_display_sync(typing_wl.display);
			wl_callback_add_listener(wl.check, &check_events, NULL);
		}
	}
	typing_flush();
}

static void
on_global(void *data, struct wl_registry *reg, uint32_t name, const char *interface, uint32_t version)
{
	(void)data;
	(void)version;
	if (!typing_wl.seat && !strcmp(interface, wl_seat_interface.name)) {
		typing_wl.seat = wl_registry_bind(reg, name, &wl_seat_interface, 1);
		real_connected();
	} else if (!typing_wl.keys_manager && !strcmp(interface, zwp_virtual_keyboard_manager_v1_interface.name)) {
		typing_wl.keys_manager = wl_registry_bind(reg, name, &zwp_virtual_keyboard_manager_v1_interface, 1);
	} else if (!wl.text_manager && !strcmp(interface, zwp_input_method_manager_v2_interface.name)) {
		wl.text_manager = wl_registry_bind(reg, name, &zwp_input_method_manager_v2_interface, 1);
	} else if (!typing_wl.compositor && !strcmp(interface, wl_compositor_interface.name)) {
		typing_wl.compositor = wl_registry_bind(reg, name, &wl_compositor_interface, 1);
	} else if (!typing_wl.shm && !strcmp(interface, wl_shm_interface.name)) {
		typing_wl.shm = wl_registry_bind(reg, name, &wl_shm_interface, 1);
	} else {
		return;
	}
	wl.names[wl.nnames++] = name;
	set_up(NULL);
}

static void
on_global_remove(void *data, struct wl_registry *reg, uint32_t name)
{
	(void)data;
	(void)reg;
	for (int i = 0; i < wl.nnames; i++) {
		wl.over = wl.over || name == wl.names[i];
	}
}

static const struct wl_registry_listener registry_events = {.global = on_global, .global_remove = on_global_remove};

static void
connect_compositor(void *data)
{
	(void)data;
	static bool said;
	wl.retry = 0;
	typing_wl.display = wl_display_connect(NULL);
	if (!typing_wl.display) {
		if (!said) {
			fprintf(stderr, "psl-shell: no connection to the compositor, the keyboard cannot type\n");
			said = true;
		}
		wl.retry = ui_timer(1, connect_compositor, NULL);
		return;
	}
	said = false;
	wl.registry = wl_display_get_registry(typing_wl.display);
	wl_registry_add_listener(wl.registry, &registry_events, NULL);
	typing_flush();
}

static void
disconnected(void)
{
	fprintf(stderr, "psl-shell: the connection to the compositor has ended\n");
	ui_unwatch(wl_display_get_fd(typing_wl.display));
	ui_timer_stop(&wl.retry);
	real_disconnected();
	if (wl.echo) {
		wl_callback_destroy(wl.echo);
	}
	if (wl.check) {
		wl_callback_destroy(wl.check);
	}
	if (typing_wl.text) {
		zwp_input_method_v2_destroy(typing_wl.text);
	}
	if (wl.text_manager) {
		zwp_input_method_manager_v2_destroy(wl.text_manager);
	}
	if (wl.keys) {
		zwp_virtual_keyboard_v1_destroy(wl.keys);
	}
	if (wl.made) {
		zwp_virtual_keyboard_v1_destroy(wl.made);
	}
	if (typing_wl.keys_manager) {
		zwp_virtual_keyboard_manager_v1_destroy(typing_wl.keys_manager);
	}
	if (typing_wl.shm) {
		wl_shm_destroy(typing_wl.shm);
	}
	if (typing_wl.compositor) {
		wl_compositor_destroy(typing_wl.compositor);
	}
	if (typing_wl.seat) {
		wl_seat_destroy(typing_wl.seat);
	}
	wl_registry_destroy(wl.registry);
	wl_display_disconnect(typing_wl.display);
	memset(&wl, 0, sizeof(wl));
	memset(&typing_wl, 0, sizeof(typing_wl));
	forget();
	ntyped = nstrokes = 0;
	not_asked_any_more();
	next = (struct field){0};
	field_update();
	wl.retry = ui_timer(1, connect_compositor, NULL);
}

static void
on_compositor(int fd, short revents, void *data)
{
	(void)fd;
	(void)data;
	struct wl_display *d = typing_wl.display;
	bool ok = true;
	reading = true;
	while (ok && wl_display_prepare_read(d) != 0) {
		ok = wl_display_dispatch_pending(d) >= 0;
	}
	ok = ok && wl_display_read_events(d) >= 0;
	sway_hear(); // which window has the keyboard, before the field in it is entered; and which keys it has used for itself
	ok = ok && wl_display_dispatch_pending(d) >= 0;
	real_heard();
	reading = false;
	// libwayland reports no error when the compositor has ended in the middle of a message.
	if (!ok || wl.over || (revents & POLLHUP)) {
		disconnected();
	} else {
		pump(); // now the keyboard is given back when it is not needed here any more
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
	keymap_fd = text ? text_fd(text, size) : -1;
	if (keymap_fd < 0) {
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

void
typing_start(void)
{
	make_keymap();
	if (getenv("WAYLAND_DISPLAY")) {
		connect_compositor(NULL);
	} else {
		fprintf(stderr, "psl-shell: WAYLAND_DISPLAY is not set, the keyboard cannot type\n");
	}
}
