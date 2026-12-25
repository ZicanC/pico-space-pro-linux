// SPDX-License-Identifier: BSL-1.0
/*
 * typing - what the files that type have in common (05-shell.md 9.8): keyboard.c is the keyboard on the screen, candidates.c
 * the real one with its small bar, typing.c the way of what is typed to the application, pinyin.c the program that makes
 * words out of letters.
 */
#ifndef PSL_SHELL_TYPING_H
#define PSL_SHELL_TYPING_H

#include "shell.h"

#include <xkbcommon/xkbcommon.h>

/*
 * psl-pinyin (pinyin.c, 9.10)
 */

#define PINYIN_WORDS 40 // at most so many are asked for at once

struct pinyin // what it says after every question
{
	bool taken;        // the key was for it
	char commit[2048]; // what has been decided just now
	char input[256];   // the letters that are being composed, "": nothing is
	char preedit[512]; // how they are shown
	int cursor;        // in preedit, bytes
	char word[PINYIN_WORDS][128]; // a longer one is cut: it is taken by its number
	int from, n;       // these are the words from ... from + n - 1
	bool more;         // there are others behind them
};

bool pinyin_there(void);  // Chinese can be typed
void pinyin_start(void);  // it will be needed in a moment
bool pinyin_ready(void);  // it runs and answers at once
void pinyin_ask(const char *line); // one thing at a time; typing_answer() follows

/*
 * What is typed (typing.c)
 */

struct field // a text field, as the input method sees it
{
	bool active;
	uint32_t hint, purpose; // of zwp_text_input_v3, the protocol of the applications
	bool tells;       // the application tells what is in it
	uint32_t sum;     // of all its text, to know the field again; 0: empty
	char before[128]; // the end of the line in front of the cursor
	// The same for something secret, of which nothing else is kept:
	bool placed;             // the application tells where the cursor is
	uint32_t cursor, anchor; // there, and where the selection begins
	bool empty;              // it says that there is no text
};
extern struct field typing_field; // the one that has the focus
extern char typing_window[32];    // the window it is in, "": none that the user sees
extern long typing_con;           // sway's number of what has the keyboard, that window or a dialog of it, 0: not known

enum
{
	PURPOSE_NORMAL = 0,
	PURPOSE_DIGITS = 2,
	PURPOSE_NUMBER = 3,
	PURPOSE_PHONE = 4,
	PURPOSE_NAME = 7,
	PURPOSE_PASSWORD = 8,
	PURPOSE_PIN = 9,
	PURPOSE_DATE = 10,
	PURPOSE_TIME = 11,
	PURPOSE_DATETIME = 12,
	PURPOSE_TERMINAL = 13,
};

void typing_start(void);
void typing_changed(unsigned what);            // CH_ bits
void typing_answer(const struct pinyin *p);    // NULL: psl-pinyin has ended
bool typing_is_char(xkb_keysym_t sym);

// What the user does. It reaches the application in this order.
// shift: held with a key that is no character. again: it is held down since there was pinyin, and only for that.
// false: it cannot be typed, and the user has been told why
bool typing_key(xkb_keysym_t sym, bool shift, bool ctrl, bool again);
void typing_text(const char *text); // as it is, whatever the language is: for tests
void typing_drop(void);             // the pinyin is not wanted any more
void typing_tapped(const char *win, double x, double y); // psl-spaced has delivered a click there: is it for a text field?
void typing_tapped_too_early(void); // a panel has opened since: whatever that was for, no keyboard comes
void typing_look(void);             // the next click may count: where the cursor is now is asked, to compare it then
bool typing_dialog_since(double at); // since then the keyboard has gone from a window to its dialog, or back
void typing_window_focused(const struct win *w, bool by_hand); // by_hand: with a pinch into it, or at its bar or a corner
bool typing_by_focus(void);          // only because of such a pinch the application has entered its field now

// The pinyin and its words. from is 0 here. typing_more: other ones, that typing_page() or typing_turn() has asked for.
// They are gone (n is 0) as soon as the pinyin changes.
extern struct pinyin typing_words, typing_more;
void typing_pick(int word);
void typing_page(int from, int n);
bool typing_waits(void); // for psl-pinyin, which is not ready, for half a second already

bool typing_chinese(void); // letters are pinyin now
bool typing_secret(void);  // in this field they never are
void typing_language(int chinese); // 1, 0, or -1: the other one

/*
 * What is typed for the shell itself: a text in a dialog, or a PIN. It takes the place of the window as long as it is there,
 * whichever keyboard is used, and nothing of it reaches a window (hold.c).
 */

struct own
{
	// A character, BackSpace, Return, an arrow ... Pinyin has become text before. It may end the matter: typing_own(who, NULL).
	void (*key)(xkb_keysym_t sym, bool shift, bool ctrl);
	void (*composing)(void);     // typing_composed() has changed. NULL: letters are never pinyin, and no keyboard comes up
	const char *(*before)(void); // with composing: the text in front of the cursor
};
void typing_own(enum hold who, const struct own *to); // HOLD_PAD, HOLD_FIELD or HOLD_LESSON; NULL: it is over
const char *typing_composed(int *cursor); // what is still pinyin, and words behind it; cursor: bytes
void typing_held(void); // for hold.c: something has changed there

/*
 * The keyboard on the screen (keyboard.c) is told:
 */

void keyboard_field_entered(void);
void keyboard_in_new_window(void); // typing_window has become another one, which has just come up
void keyboard_field_left(void); // typing_field and typing_window still say which one
void keyboard_field_changed(bool purpose); // what is in it; purpose: also what belongs into it
void keyboard_window_focused(const struct win *w, bool by_hand); // it has got it now. by_hand: as in typing_window_focused()
void keyboard_window_closes(const char *win); // it is about to, and enters its field once more because of that
void keyboard_tapped(const char *win, double x, double y); // the user has clicked into the field, at this point of its window
bool keyboard_comes(void);    // by itself, for the field of an application
void keyboard_real_key(void); // a real one is typed on
void keyboard_words(void);    // typing_words or typing_waits()
void keyboard_further(void);  // typing_more
void keyboard_language(void); // what typing_chinese(), typing_secret() or pinyin_there() says
void keyboard_own(bool on);   // there is a text field of the shell itself, or not any more
void keyboard_call(void);     // for that field: the user wants it, although there is a real keyboard
void keyboard_put_away(void);
void keyboard_dismiss(void);  // and it does not come up again for the field that is behind before the user wants it

const char *typing_before(void); // the text in front of the cursor, NULL: nobody tells it
bool typing_for_own(void);       // it goes into a text field of the shell itself
bool typing_taken(void);         // the keys of a real keyboard come here first. false: another program has them, or nobody can
bool typing_words_behind(void);  // the words for a real keyboard stand behind the pinyin, there is no small bar
void typing_say(bool chinese);   // a message with the language

const char *text_tail(const char *s, double w, struct ui_text style); // the end of a text, as much as has room in w

/*
 * The real keyboard (candidates.c): what typing.c and it do for each other
 */

#define BAR_WORDS 7 // in the small bar, at most

extern struct typing_wl // the connection to the compositor. NULL: it does not have that
{
	struct wl_display *display;
	struct wl_seat *seat;
	struct wl_compositor *compositor;
	struct wl_shm *shm;
	struct zwp_virtual_keyboard_manager_v1 *keys_manager;
	struct zwp_input_method_v2 *text;
} typing_wl;
void typing_flush(void); // sends the requests that have been made

void typing_real_key(uint32_t time, uint32_t code, bool released, xkb_keysym_t sym, bool shift, bool ctrl, bool again);
void typing_real_mods(uint32_t depressed, uint32_t latched, uint32_t locked, uint32_t group);
void typing_turn(int by);  // -1, 1: other words for the small bar
void typing_aside(void);   // the other language for the moment
bool typing_by_real(void); // the last key was a real one

void real_connected(void); // there is a seat
void real_bound(void);     // sway has used a key for itself
void real_heard(void);     // the keys that were waiting have been read
void real_lost(void);      // the input method ends
void real_disconnected(void);
void real_fit(bool want, bool busy); // the keys come here first; they still have to while busy
void real_send_key(uint32_t time, uint32_t code, bool pressed); // on to the application
void real_send_mods(const uint32_t mods[4]);
// This key was not for the application: for the pinyin, or for the shell itself.
void real_taken(uint32_t code, xkb_keysym_t sym, bool shift, bool pinyin);
void real_let_go(void);    // the application never sees the end of the keys that are down
void real_words(void);     // as keyboard_words()
int real_shows(void);      // how many of the words have room in the small bar
bool real_there(void);     // the keys come here first, or something stands at the cursor
void real_left(void);      // the text field has lost the focus
void real_aside(bool chinese); // the user has changed the language for the moment
void real_shots(const char *dir);

#endif
