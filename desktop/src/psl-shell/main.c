// SPDX-License-Identifier: BSL-1.0
/*
 * psl-shell - the panels of the spatial desktop: library, dock, control centre, tasks,
 * notifications, the bars under the windows, menus, dialogs. psl-spaced decides where they are and
 * what the user points at; this program draws them and does what is clicked.
 * desktop/docs/05-shell.md
 *
 *   psl-shell                       runs in the session, started by psl-shell.service
 *   psl-shell --settings            the settings application, an ordinary window (9.9)
 *   psl-shell --shots DIR [part…]   draws the panels with made-up data into DIR and checks them; needs nothing
 *
 * Environment: PSL_SPACED_SHELL_SOCKET (default $XDG_RUNTIME_DIR/psl-desktop/shell.sock), SWAYSOCK,
 * PSL_SHELL_DATA (default /usr/share/psl/shell), PSL_SHELL_CONF (default /etc/psl/desktop/shell.conf),
 * PSL_SHELL_LANGUAGE (only for --shots: zh, en).
 */
#define _GNU_SOURCE
#include "shell.h"

#include "../shell-proto/shell_proto.h"

#include <locale.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>

// Order matters: what a part uses is started before it. And an action is for the first one that wants it: while it is locked
// and during the first use some are something else (6.8).
static const struct part *const parts[] = {
    &part_lock,    &part_setup,  &part_settings, &part_spaces,       &part_apps,    &part_wins,     &part_status,   &part_mode,
    &part_feedback, &part_menu,  &part_dialog,   &part_library,      &part_dock,    &part_tasks,    &part_notes,    &part_control,
    &part_picture, &part_bars,   &part_keyboard, &part_palm,         &part_spaces_panel, &part_lesson,
};
#define NPARTS ((int)(sizeof(parts) / sizeof(parts[0])))
static const struct part *const prefs_parts[] = {&part_settings, &part_apps, &part_status, &part_prefs}; // --settings

static const struct part *const *running = parts;
static int nrunning = NPARTS;
static unsigned pending;

void
shell_changed(unsigned what)
{
	pending |= what;
}

static bool exclusive_coming(void);

static void
before_draw(void)
{
	// A part may change something while it is told about a change.
	for (int round = 0; pending && round < 8; round++) {
		unsigned what = pending;
		pending = 0;
		for (int i = 0; i < nrunning; i++) {
			if (running[i]->changed) {
				running[i]->changed(what);
			}
		}
	}
	if (running == parts) {
		hold_escape(ui_connected() && shell_front() != NULL, ui_connected() && exclusive_coming());
	}
}

// Only one of these is there at a time (3.4).
static const char *const exclusive[] = {"library", "control", "tasks", "notes", "spaces"};
#define NEXCLUSIVE (sizeof(exclusive) / sizeof(exclusive[0]))

// Only these are opened by a command (8.5). The others belong to something that goes on, and would do nothing without it.
static bool
always_there(const char *panel)
{
	for (size_t i = 0; i < NEXCLUSIVE; i++) {
		if (!strcmp(panel, exclusive[i])) {
			return true;
		}
	}
	return false;
}

static bool
wanted(const char *panel)
{
	const struct panel *p = panel_find(panel);
	return p && panel_wanted(p);
}

// Something modal is there (3.7): what is behind it, also the button that closes a panel, cannot be reached.
static bool
asking(void)
{
	return wanted("dialog") || wanted("power") || wanted("pin");
}

static bool
exclusive_wanted(void)
{
	for (size_t i = 0; i < NEXCLUSIVE; i++) {
		if (wanted(exclusive[i])) {
			return true;
		}
	}
	return false;
}

static bool
exclusive_coming(void)
{
	for (size_t i = 0; i < NEXCLUSIVE; i++) {
		const struct panel *p = panel_find(exclusive[i]);
		if (p && panel_coming(p)) {
			return true;
		}
	}
	return false;
}

bool
shell_busy(void)
{
	return exclusive_wanted() || asking();
}

// For what the user asks for. Not behind a question, that has to be answered first. psl-spaced puts away the two others that
// are modal.
void
shell_open(const char *panel, const char *from)
{
	struct panel *p = panel_find(panel);
	if (p && !(always_there(panel) && wanted("dialog"))) {
		panel_show(p, from);
	}
}

void
shell_close(const char *panel)
{
	struct panel *p = panel_find(panel);
	if (p && !strcmp(panel, "keyboard") && keyboard_on()) {
		keyboard_toggle(); // as its button does: the pinyin goes too, and it does not come back by itself (9.8)
	} else if (p) {
		panel_hide(p);
	}
}

void
shell_toggle(const char *panel, const char *from)
{
	struct panel *p = panel_find(panel);
	if (p && p->on && !asking()) {
		panel_hide(p);
	} else {
		shell_open(panel, from); // also when it is open behind something modal: what is wanted is to see it
	}
}

static void
on_action(const struct sm_msg *m)
{
	const char *name = sm_get_or(m, "name", ""), *by = sm_get_or(m, "by", "program");
	for (int i = 0; mode_lets_action(name) && i < NPARTS; i++) {
		if (parts[i]->action && parts[i]->action(name, by)) {
			return;
		}
	}
}

struct panel *
shell_front(void)
{
	for (size_t i = 0; i < NEXCLUSIVE; i++) {
		struct panel *p = panel_find(exclusive[i]);
		if (p && p->on) {
			return p;
		}
	}
	return NULL;
}

// Into the log go the words, but no digits: somebody may have tried to say a PIN (6.9).
static void
not_done(const char *why, const char *words)
{
	char text[256];
	copy_str(text, sizeof(text), words);
	for (char *c = text; *c; c++) {
		*c = *c >= '0' && *c <= '9' ? '#' : *c;
	}
	fprintf(stderr, "psl-shell: %s: %s\n", why, text);
}

static void
on_command(const struct sm_msg *m)
{
	char text[4096];
	char *argv[32];
	int argc = 0;
	copy_str(text, sizeof(text), sm_get_or(m, "text", ""));
	for (size_t n = strlen(text); n > 0 && text[n - 1] == ' '; n--) {
		text[n - 1] = 0;
	}
	for (char *save = NULL, *w = strtok_r(text, " ", &save); w && argc < 31;) {
		argv[argc++] = w;
		// These end with one text: there are blanks in the names of some applications.
		int last = !strcmp(argv[0], "set") ? 2 : !strcmp(argv[0], "launch") ? 1 : 31;
		w = strtok_r(NULL, argc == last ? "" : " ", &save);
	}
	argv[argc] = NULL;
	if (!mode_lets_command(argc, argv)) {
		not_done("not while it is locked, or during the first use", argc ? argv[0] : "");
	} else if (argc == 2 && !strcmp(argv[0], "open") && always_there(argv[1])) {
		shell_open(argv[1], NULL);
	} else if (argc == 2 && !strcmp(argv[0], "close")) {
		shell_close(argv[1]);
	} else if (argc == 2 && !strcmp(argv[0], "toggle") && always_there(argv[1])) {
		shell_toggle(argv[1], NULL);
	} else if (argc == 1 && !strcmp(argv[0], "close-panel")) {
		if (shell_front() && !asking()) {
			panel_hide(shell_front());
		}
	} else if (argc == 1 && !strcmp(argv[0], "dock")) {
		struct sm_out *o = ui_msg("do");
		sm_str(o, "name", "dock"); // it comes in front of the user, as if it were new (3.5)
		ui_send(o);
	} else {
		for (int i = 0; argc && i < NPARTS; i++) {
			if (parts[i]->command && parts[i]->command(argc, argv)) {
				return;
			}
		}
		not_done("unknown command", sm_get_or(m, "text", ""));
	}
}

static void
on_message(const struct sm_msg *m)
{
	if (!strcmp(m->verb, "hello")) {
		// In this order, and before the first panel (10.1): the panels are made when all messages have been read.
		mode_hello(m);
		spaces_hello(sm_int_or(m, "space", 0));
		settings_send();
		apps_expect();
	}
	if (wins_message(m)) {
		return;
	}
	for (int i = 0; i < NPARTS; i++) {
		if (parts[i]->message) {
			parts[i]->message(m);
		}
	}
	if (!strcmp(m->verb, "action")) {
		on_action(m);
	} else if (!strcmp(m->verb, "cmd")) {
		on_command(m);
	} else if (!strcmp(m->verb, "immersion")) {
		settings_immersion(sm_num_or(m, "value", settings.immersion), !strcmp(sm_get_or(m, "phase", "move"), "end"));
	} else if (!strcmp(m->verb, "error")) {
		fprintf(stderr, "psl-shell: psl-spaced says: %s\n", sm_get_or(m, "text", ""));
	}
}

static int
shots(int argc, char **argv)
{
	const char *lang = getenv("PSL_SHELL_LANGUAGE");
	lang = lang ? lang : "auto";
	ui_language(lang);
	if (!strcmp(lang, "zh") && !ui_chinese()) {
		fprintf(stderr, "psl-shell: no font here has the Chinese characters\n");
		return 1;
	}
	struct ui_text st = {.size = 16};
	if (ui_text_width("What’s", st) > ui_text_width("What's", st) + 4) {
		fprintf(stderr, "psl-shell: the mark in What’s takes the room of a Chinese character\n");
		return 1;
	}
	sample_fill(); // with names in that language
	copy_str(settings.language, sizeof(settings.language), lang); // a part that changes a setting sets the language again
	for (int i = 0; i < NPARTS; i++) {
		bool wanted = argc < 2;
		for (int k = 1; k < argc; k++) {
			wanted = wanted || !strcmp(argv[k], parts[i]->name);
		}
		if (wanted && parts[i]->shots) {
			parts[i]->shots(argv[0]);
		}
	}
	if (argc < 2 || !strcmp(argv[1], part_prefs.name)) {
		part_prefs.shots(argv[0]);
	}
	printf("%d problems\n", ui_problems());
	return ui_problems() ? 1 : 0;
}

int
main(int argc, char **argv)
{
	setlocale(LC_ALL, "");
	setlocale(LC_NUMERIC, "C"); // numbers in messages and files have a point
	setvbuf(stdout, NULL, _IOLBF, 0);
	const char *data = getenv("PSL_SHELL_DATA");
	bool offline = argc >= 3 && !strcmp(argv[1], "--shots"), prefs = argc == 2 && !strcmp(argv[1], "--settings");
	if (argc > 1 && !offline && !prefs) {
		fprintf(stderr, "usage: psl-shell | psl-shell --settings | psl-shell --shots DIR [part...]\n");
		return 2;
	}
	// Pango makes a thread of its own here. It must not take a signal that is meant for the loop, which would not wake up.
	sigset_t both, before;
	sigemptyset(&both);
	sigaddset(&both, SIGTERM);
	sigaddset(&both, SIGINT);
	sigprocmask(SIG_BLOCK, &both, &before);
	ui_init(data && data[0] ? data : "/usr/share/psl/shell", offline);
	sigprocmask(SIG_SETMASK, &before, NULL);
	if (offline) {
		return shots(argc - 2, argv + 2);
	}
	ui_before_draw = before_draw;
	if (prefs) {
		running = prefs_parts;
		nrunning = (int)(sizeof(prefs_parts) / sizeof(prefs_parts[0]));
		settings_remote();
		for (int i = 0; i < nrunning; i++) {
			if (running[i]->start) {
				running[i]->start();
			}
		}
		shell_changed(~0u);
		return ui_run();
	}
	prctl(PR_SET_DUMPABLE, 0); // what is typed, a PIN too, would be in a core file (6.9)
	char path[256];
	const char *sock = getenv("PSL_SPACED_SHELL_SOCKET"), *rt = getenv("XDG_RUNTIME_DIR");
	if (!sock && !rt) {
		fprintf(stderr, "psl-shell: XDG_RUNTIME_DIR is not set\n");
		return 1;
	}
	if (sock) {
		copy_str(path, sizeof(path), sock);
	} else {
		snprintf(path, sizeof(path), "%s/psl-desktop/shell.sock", rt);
	}
	ui_on_message = on_message;
	for (int i = 0; i < NPARTS; i++) {
		if (parts[i]->start) {
			parts[i]->start();
		}
	}
	shell_changed(~0u);
	ui_connect(path);
	int rc = ui_run();
	settings_flush();
	spaces_flush();
	picture_end();
	return rc;
}
