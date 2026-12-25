// SPDX-License-Identifier: BSL-1.0
/*
 * hold.c - keeps what is typed and clicked with a real keyboard or a mouse from the windows (05-shell.md 6.9 and 9.7): while
 * the headset is locked, during the first use, while a PIN is typed, while a text is typed into a dialog, and in the lesson
 * about typing.
 *
 * Several things do that together, because each of them alone can fail:
 * - The keys come to this program before they reach any window, through the input method (typing.c, candidates.c). That does
 *   not work when another input method runs.
 * - The focus goes to a workspace without a window. That does not work when there is none, and a new window may come up there.
 * - sway changes to the binding mode psl-shut: the keys of the headset do what they always do, the shortcuts and the buttons of
 *   a mouse nothing. Screens and tablets that are touched are switched off. Not for a text in a dialog and in the lesson:
 *   there the shortcuts go on working.
 * - The pointer of a mouse is put on the display without a window. The displays stand thousands of pixels apart, so no mouse
 *   gets from one to the next. sway passes over the bindings of the buttons while Num Lock is on or two of them are down.
 *
 * sway forgets the binding mode when it reads its configuration again, so it is set again then, and whenever something else has
 * changed it. The scripts of the session choose it themselves (8.9), for the time when this program is not there.
 *
 * The other way round, one key is kept from the windows while everything is open: Esc, as long as there is a panel that it
 * closes (10.4).
 */
#define _GNU_SOURCE
#include "sway.h"
#include "typing.h"

#include <string.h>

#define OPEN "psl-shell"
#define SHUT "psl-shut"
#define TOUCHED(what) "input type:touch events " what "; input type:tablet_tool events " what
// Esc. Should this program not be there any more, the first press takes the binding away.
#define ESCAPE "--inhibited Escape"
#define ESCAPE_ON "bindsym --no-repeat " ESCAPE " exec psl-spacectl shell close-panel || swaymsg -- unbindsym " ESCAPE
#define ESCAPE_OFF "unbindsym " ESCAPE
#define AGAIN 0.1   // s: sway is not asked more often for the workspace without a window, should it not be able to do it
#define SETTLED 0.5 // s: by then sway has heard all that psl-spaced did in the windows before it hid them

static bool holds[HOLDS];
static bool decided; // mode.c has said which mode it is: before that nothing is given back
static bool set;     // the binding mode is ours to take back
static bool aside;   // the pointer is on the display without a window
static int escape = -1; // whether Esc is bound, -1: nobody knows. sway may still have what this program has left when it failed
static int again_timer, aside_timer;

bool
keys_held_by(enum hold who)
{
	return holds[who];
}

bool
keys_held(void)
{
	return holds[HOLD_MODE] || holds[HOLD_PAD] || holds[HOLD_FIELD] || holds[HOLD_LESSON];
}

static bool
shut(void)
{
	return holds[HOLD_MODE] || holds[HOLD_PAD];
}

// Into the corner of a display, where nothing of an application lights up.
static void
pointer_to(const long corner[2])
{
	sway_command("seat * cursor set %ld %ld", corner[0] + 1, corner[1] + 1);
}

static void
pointer_again(void *data)
{
	(void)data;
	aside_timer = 0;
	pointer_to(sway_rest_corner);
}

// Afterwards it goes to the window that gets the keyboard back, however long that takes: there a mouse goes on.
static void
set_pointer(void)
{
	const struct sway_desk *back = sway_desk_find(sway_focus);
	if (shut() == aside || !sway_rest[0] || (aside && !back)) {
		return;
	}
	aside = !aside;
	ui_timer_stop(&aside_timer);
	pointer_to(aside ? sway_rest_corner : back->corner);
	if (aside) {
		aside_timer = ui_timer(SETTLED, pointer_again, NULL);
	}
}

static void
set_binding(void)
{
	if (shut()) {
		set = true;
		sway_command("mode " SHUT "; " TOUCHED("disabled"));
	} else if (set || !strcmp(sway_mode, SHUT)) {
		aside = aside || !set; // this program has ended while it was so, and has left the pointer there as well
		set = false;
		sway_command("mode " OPEN "; " TOUCHED("enabled"));
	}
}

void
hold_keys(enum hold who, bool on)
{
	bool was = keys_held(), was_shut = shut(), first = who == HOLD_MODE && !decided;
	decided = decided || who == HOLD_MODE;
	if (holds[who] == on && !first) {
		return;
	}
	holds[who] = on;
	if (shut() != was_shut || first) {
		set_binding();
		aside = aside && !shut(); // it may still wait for a window since the last time, and be somewhere else by now
		set_pointer();
	}
	typing_held();
	if (keys_held() != was) {
		keys_held() ? wins_rest() : wins_wake();
	}
}

void
hold_again(void)
{
	escape = -1;
	if (shut()) {
		set_binding();
		aside = false;
		set_pointer();
	}
	if (keys_held()) {
		wins_rest();
	}
}

void
hold_binding(void)
{
	if (decided && shut() != !strcmp(sway_mode, SHUT)) {
		set_binding();
		set_pointer();
	}
}

// A text in a dialog has Esc for itself. The commands go in one piece, with the mode in front: so it is never bound in another
// one. While that is psl-shut nothing is done, and nothing need be: what is bound in this one does not work there. When one panel
// takes the place of another, psl-spaced says first that the one has gone: for a moment there is none.
void
hold_escape(bool panel, bool next)
{
	const int on = (panel || (next && escape == 1)) && !keys_held();
	if (decided && !shut() && sway_on() && escape != on) {
		escape = on;
		sway_command("mode " OPEN "; %s", on ? ESCAPE_ON : ESCAPE_OFF);
	}
}

static void
look_again(void *data)
{
	(void)data;
	again_timer = 0;
	hold_focus();
}

void
hold_focus(void)
{
	set_pointer();
	if (keys_held() && sway_focus[0] && !again_timer) {
		again_timer = ui_timer(AGAIN, look_again, NULL);
		wins_rest();
	}
}
