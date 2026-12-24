// SPDX-License-Identifier: BSL-1.0
/*
 * mode.c - as always, locked, or the first use (desktop/docs/05-shell.md 6.8, 10.1). psl-spaced keeps the mode and what can be
 * seen in it, because the windows are there also without this program. Which one it is to be is decided here, and what the
 * other parts do about it begins here.
 */
#define _GNU_SOURCE
#include "../shell-proto/shell_proto.h"
#include "shell.h"

#include <string.h>

enum mode shell_mode;
static const char *const names[] = {[MODE_OPEN] = "open", [MODE_SHUT] = "shut", [MODE_SETUP] = "setup"};

static int asked; // so many times, and psl-spaced has not answered yet. What it says until then is from before
static bool worn = true, worn_known;

static void
enter(enum mode to)
{
	enum mode was = shell_mode;
	shell_mode = to;
	hold_keys(HOLD_MODE, to != MODE_OPEN); // before anything else
	notes_quiet(QUIET_LOCKED, to != MODE_OPEN);
	if (to != MODE_OPEN) {
		setup_card_end();
		lessons_end();
	}
	if (to == MODE_OPEN || (to == MODE_SHUT && !settings.setup)) {
		setup_end(); // it would only go on when it is the first use
	}
	if (was != MODE_SHUT && to == MODE_SHUT) {
		lock_begin();
	} else if (was != to) {
		lock_end(); // also for a new PIN: in the first use nobody would see the pad, but it would keep the keyboard
	}
	if (to == MODE_SETUP && !setup_going_on()) {
		setup_begin(false);
	}
	shell_changed(CH_MODE);
}

// from: the mode it is in as far as is known here, NULL: nobody has said it yet. psl-spaced may have locked by itself
// meanwhile (6.9): then this changes nothing, and it answers with the mode that it is.
static void
say(enum mode to, const char *from)
{
	struct sm_out *m = ui_msg("mode");
	sm_str(m, "name", names[to]);
	if (from) {
		sm_str(m, "from", from);
	}
	ui_send(m);
	asked++;
}

void
mode_ask(enum mode to)
{
	if (to != shell_mode) {
		say(to, names[shell_mode]);
		enter(to);
	}
}

void
mode_unlocked(void)
{
	mode_ask(settings.setup ? MODE_SETUP : MODE_OPEN);
}

bool
mode_worn(void)
{
	return worn;
}

bool
mode_worn_known(void)
{
	return worn_known;
}

static enum mode
mode_of(const char *name)
{
	return !strcmp(name, names[MODE_SHUT]) ? MODE_SHUT : !strcmp(name, names[MODE_SETUP]) ? MODE_SETUP : MODE_OPEN;
}

static void
set_worn(const char *on)
{
	worn_known = strcmp(on, "none") != 0;
	worn = strcmp(on, "0") != 0;
}

// The table in 10.1
void
mode_hello(const struct sm_msg *m)
{
	const char *said = sm_get_or(m, "mode", "none");
	enum mode is = mode_of(said), want;
	bool nobody = !strcmp(said, "none"); // the session has just begun
	set_worn(sm_get_or(m, "worn", "none"));
	if (lock_has_pin() && (nobody || is == MODE_SHUT || shell_mode == MODE_SHUT)) {
		want = MODE_SHUT; // the last one: psl-spaced ended before it got to know that, or could not write it down. Only this side unlocks
	} else if (is == MODE_OPEN && !nobody) {
		want = MODE_OPEN;
	} else {
		want = settings.setup || (is == MODE_SETUP && setup_going_on()) ? MODE_SETUP : MODE_OPEN;
	}
	asked = 0;
	if (nobody || want != is) { // also the mode in which it is anyway: from now on it is not the beginning any more
		say(want, nobody ? NULL : names[is]);
	}
	enter(want);
}

bool
mode_lets_action(const char *name)
{
	return shell_mode == MODE_OPEN ||
	       list_has("home,recenter,room_on,room_off,pointing,volume_up,volume_down,next,previous,choose", name);
}

bool
mode_lets_command(int argc, char **argv)
{
	return shell_mode == MODE_OPEN || (argc > 0 && list_has("power,lock", argv[0])) ||
	       (argc == 2 && !strcmp(argv[0], "pin") && !strcmp(argv[1], "removed")) ||
	       (shell_mode == MODE_SETUP && argc > 0 && !strcmp(argv[0], "set"));
}

static void
message(const struct sm_msg *m)
{
	if (!strcmp(m->verb, "mode")) {
		enum mode is = mode_of(sm_get_or(m, "name", ""));
		asked -= asked > 0; // or it has locked by itself: then it says the same again when it answers
		if (!asked && is != shell_mode) {
			enter(is);
		}
	} else if (!strcmp(m->verb, "worn")) {
		set_worn(sm_get_or(m, "on", "1"));
		shell_changed(CH_MODE);
	}
}

const struct part part_mode = {.name = "mode", .message = message};
