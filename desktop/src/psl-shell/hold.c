// SPDX-License-Identifier: BSL-1.0
/*
 * hold.c - keeps what is typed and clicked with a real keyboard or a mouse from the windows (05-shell.md 6.9 and 9.7): while
 * the headset is locked, during the first use, while a PIN is typed, and while a text is typed into a dialog.
 *
 * Three things do that together, because each of them alone can fail:
 * - The keys come to this program before they reach any window, through the input method (typing.c, candidates.c). That does
 *   not work when another input method runs.
 * - The focus goes to a workspace without a window. That does not work when there is none, and a new window may come up there.
 * - sway changes to the binding mode psl-shut: the keys of the headset do what they always do, the shortcuts and the buttons of
 *   a mouse nothing. Screens and tablets that are touched are switched off. Not for a text in a dialog: there the shortcuts
 *   go on working.
 *
 * sway forgets the last one when it reads its configuration again, so it is set again then, and whenever something else has
 * changed it. The scripts of the session choose the binding mode themselves (8.9), for the time when this program is not there.
 */
#define _GNU_SOURCE
#include "sway.h"
#include "typing.h"

#include <string.h>

#define OPEN "psl-shell"
#define SHUT "psl-shut"
#define TOUCHED(what) "input type:touch events " what "; input type:tablet_tool events " what
#define AGAIN 0.1 // s: sway is not asked more often for the workspace without a window, should it not be able to do it

static bool holds[HOLDS];
static bool decided; // mode.c has said which mode it is: before that nothing is given back
static bool set;     // the binding mode is ours to take back
static int again_timer;

bool
keys_held_by(enum hold who)
{
	return holds[who];
}

bool
keys_held(void)
{
	return holds[HOLD_MODE] || holds[HOLD_PAD] || holds[HOLD_FIELD];
}

static bool
shut(void)
{
	return holds[HOLD_MODE] || holds[HOLD_PAD];
}

static void
set_binding(void)
{
	if (shut()) {
		set = true;
		sway_command("mode " SHUT "; " TOUCHED("disabled"));
	} else if (set || !strcmp(sway_mode, SHUT)) {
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
	}
	typing_held();
	if (keys_held() != was) {
		keys_held() ? wins_rest() : wins_wake();
	}
}

void
hold_again(void)
{
	if (shut()) {
		set_binding();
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
	if (keys_held() && sway_focus[0] && !again_timer) {
		again_timer = ui_timer(AGAIN, look_again, NULL);
		wins_rest();
	}
}
