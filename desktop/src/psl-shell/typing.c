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
static struct field next; // what the events say; it counts when "done" comes
static bool entered;      // there was an "activate" since the last "done"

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
// takes the place of all that was shown of it before.
static void
send_text(void)
{
	char text[1024] = "";
	size_t len = 0;
	int n = 0;
	while (n < nstrokes && len + 8 <= sizeof(text) && goes_as_text(&strokes[n])) {
		len += (size_t)xkb_keysym_to_utf8(strokes[n++].sym, text + len, sizeof(text) - len) - 1;
	}
	wl.echo = wl_display_sync(typing_wl.display);
	wl_callback_add_listener(wl.echo, &echo_events, NULL);
	wl.echo_serial = wl.serial;
	wl.echo_count = n;
	sent = n == nstrokes ? composed_there() : (struct preedit){0};
	if (len) {
		zwp_input_method_v2_commit_string(typing_wl.text, text);
	}
	if (sent.text[0]) {
		zwp_input_method_v2_set_preedit_string(typing_wl.text, sent.text, sent.cursor, sent.cursor);
	}
	zwp_input_method_v2_commit(typing_wl.text, wl.serial);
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
	while (done < nstrokes && !wl.echo) {
		const struct stroke *s = &strokes[done];
		int made;
		// A key for the pinyin only goes on when there is none. What the application still shows of it has to go first.
		if (goes_as_text(s) || (shown.text[0] && concerns_pinyin(s))) {
			take_off(strokes, &nstrokes, done);
			done = 0;
			send_text();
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
	if (differs && !nstrokes && !wl.echo && typing_wl.text && typing_field.active) {
		send_text();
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
	typing_more.n = 0;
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

// Other words in the small bar.
static enum fate
turn(int by)
{
	const struct pinyin *p = typing_more.n ? &typing_more : &typing_words;
	int from = first_word() + by * BAR_WORDS;
	if (from >= p->from + p->n && !p->more) {
		real_words(); // there are none; the bar may have gone before a key for the application
		return DONE;
	}
	if (from <= 0) {
		typing_more.n = 0;
		real_words();
		tell_own();
		return DONE;
	}
	ask_further(from, BAR_WORDS);
	return WAITS;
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
		if (number >= MIN((typing_more.n ? &typing_more : &typing_words)->n, BAR_WORDS)) {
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
	real_fit((words || keys_held()) && wl.usable, ntyped || (typing_words.input[0] && !typing_chinese()) || nstrokes || wl.echo);
	watch_waiting();
	tell_language();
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
		typing_more.n = 0; // a page of the list on the screen, which closes
		words_changed();
	}
	type((struct stroke){.what = REAL_KEY, .sym = sym, .shift = shift, .ctrl = ctrl, .released = released, .again = again,
	                     .n = {time, code}});
}

void
typing_real_mods(uint32_t depressed, uint32_t latched, uint32_t locked, uint32_t group)
{
	type((struct stroke){.what = REAL_MODS, .n = {depressed, latched, locked, group}});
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
	}
	pump();
}

/*
 * The text field that has the focus.
 */

static void
leave_field(void)
{
	keyboard_field_left();
	typing_window[0] = 0;
}

static void
enter_field(const char *win)
{
	copy_str(typing_window, sizeof(typing_window), win);
	keyboard_field_entered();
}

// Takes over what the events have said.
static void
field_update(void)
{
	const struct field old = typing_field;
	if (secret(&next)) {
		next.tells = false;
		next.sum = 0;
		next.before[0] = 0;
	}
	if (typing_window[0] && (entered || !next.active)) {
		leave_field();
	}
	if (entered || !next.active) {
		shown = (struct preedit){0}; // the application has forgotten it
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
		enter_field(w->id);
	} else if (typing_window[0] && typing_field.purpose != old.purpose) {
		keyboard_field_changed(true);
	}
	if (typing_field.active != old.active || typing_field.tells != old.tells || strcmp(typing_field.before, old.before) != 0) {
		keyboard_field_changed(false);
	}
	pump();
}

void
typing_changed(unsigned what)
{
	if ((what & CH_WINS) && !keys_held()) {
		const struct win *w = win_focused();
		// sway leaves the focus with a window that the user has minimised.
		if (typing_window[0] && !w) {
			leave_field();
		} else if (typing_field.active && w && !typing_window[0]) {
			enter_field(w->id);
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
	const struct own *now = owns[HOLD_PAD] ? owns[HOLD_PAD] : keys_held_by(HOLD_MODE) ? NULL : owns[HOLD_FIELD];
	bool had = typing_for_own();
	if (now == own && keys_held() == was_held) {
		return;
	}
	was_held = keys_held();
	own = now;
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
	real_left(); // at once: the window may be about to go
	typing_flush();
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
	if (typing_wl.seat && typing_wl.keys_manager && !wl.keys && keymap) {
		wl.keys = zwp_virtual_keyboard_manager_v1_create_virtual_keyboard(typing_wl.keys_manager, typing_wl.seat);
		zwp_virtual_keyboard_v1_keymap(wl.keys, WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1, keymap_fd, keymap_size);
	}
	if (typing_wl.seat && wl.text_manager && !typing_wl.text) {
		wl.serial = 0;
		typing_wl.text = zwp_input_method_manager_v2_get_input_method(wl.text_manager, typing_wl.seat);
		zwp_input_method_v2_add_listener(typing_wl.text, &text_events, NULL);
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
	while (ok && wl_display_prepare_read(d) != 0) {
		ok = wl_display_dispatch_pending(d) >= 0;
	}
	ok = ok && wl_display_read_events(d) >= 0 && wl_display_dispatch_pending(d) >= 0;
	// libwayland reports no error when the compositor has ended in the middle of a message.
	if (!ok || wl.over || (revents & POLLHUP)) {
		disconnected();
	} else {
		typing_flush();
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
