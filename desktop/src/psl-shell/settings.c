// SPDX-License-Identifier: BSL-1.0
/*
 * settings.c - the settings of the shell (05-shell.md 7): /etc/psl/desktop/shell.conf gives the defaults,
 * ~/.config/psl-desktop/shell.conf holds what the user has changed.
 */
#define _GNU_SOURCE
#include "shell.h"

#include "../shell-proto/shell_proto.h"

#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct settings settings;
static struct settings base; // the defaults
static char user_file[512];
static int save_timer;
static bool dirty;

enum key_kind
{
	K_CHOICE, // one of the words in choices
	K_TEXT,
	K_NUMBER, // 0 ... 1
	K_BOOL,
};
static const struct key
{
	const char *name;
	enum key_kind kind;
	size_t offset, size;
	const char *choices;
	bool user; // may be changed by the user, is written to the file
} keys[] = {
#define F(field) offsetof(struct settings, field), sizeof(((struct settings *)0)->field)
    {"pointing", K_CHOICE, F(pointing), "eyes,head", true},
    {"pinch", K_CHOICE, F(pinch), "light,standard,firm", true},
    {"window_size", K_CHOICE, F(window_size), "large,medium,small", true},
    {"immersion", K_NUMBER, F(immersion), NULL, true},
    {"dnd", K_BOOL, F(dnd), NULL, true},
    {"language", K_CHOICE, F(language), "auto,zh,en", true},
    {"keyboard", K_CHOICE, F(keyboard), "auto,asked", true},
    {"dock", K_TEXT, F(dock), NULL, true},
    {"hidden", K_TEXT, F(hidden), NULL, true},
    {"sizes", K_TEXT, F(sizes), NULL, true},
    {"first", K_TEXT, F(first), NULL, false},
    {"hide", K_TEXT, F(hide), NULL, false},
    {"names_zh", K_TEXT, F(names_zh), NULL, false},
#undef F
};
#define NKEYS (sizeof(keys) / sizeof(keys[0]))

static bool
key_set(struct settings *s, const struct key *k, const char *value)
{
	char *at = (char *)s + k->offset;
	switch (k->kind) {
	case K_CHOICE:
		if (!list_has(k->choices, value)) {
			return false;
		}
		copy_str(at, k->size, value);
		return true;
	case K_TEXT:
		copy_str(at, k->size, value);
		return true;
	case K_NUMBER: {
		char *end;
		double v = strtod(value, &end);
		if (end == value || *end || !isfinite(v) || v < 0 || v > 1) {
			return false;
		}
		*(double *)(void *)at = v;
		return true;
	}
	case K_BOOL:
		if (strcmp(value, "0") != 0 && strcmp(value, "1") != 0) {
			return false;
		}
		*(bool *)at = value[0] == '1';
		return true;
	}
	return false;
}

static void
key_get(const struct settings *s, const struct key *k, char *out, size_t size)
{
	const char *at = (const char *)s + k->offset;
	switch (k->kind) {
	case K_CHOICE:
	case K_TEXT: copy_str(out, size, at); break;
	case K_NUMBER: snprintf(out, size, "%.4g", *(const double *)(const void *)at); break;
	case K_BOOL: snprintf(out, size, "%d", *(const bool *)at); break;
	}
}

static void
load(struct settings *s, const char *path, bool user)
{
	char *text = read_file(path, 65536);
	if (!text) {
		return;
	}
	int line = 0;
	for (char *p = text; *p;) {
		line++;
		char *end = p + strcspn(p, "\n");
		char *next = *end ? end + 1 : end;
		*end = 0;
		if (end > p && end[-1] == '\r') {
			end[-1] = 0;
		}
		char *eq = strchr(p, '=');
		if (p[0] && p[0] != '#') {
			const struct key *k = NULL;
			if (eq) {
				*eq = 0;
				for (size_t i = 0; i < NKEYS; i++) {
					k = !strcmp(keys[i].name, p) && (keys[i].user || !user) ? &keys[i] : k;
				}
			}
			if (!k || !key_set(s, k, eq + 1)) {
				fprintf(stderr, "psl-shell: %s line %d is left out\n", path, line);
			}
		}
		p = next;
	}
	free(text);
}

static void
save(void *data)
{
	(void)data;
	save_timer = 0;
	dirty = false;
	static char text[8192], value[2048], old[2048];
	size_t n = (size_t)snprintf(text, sizeof(text), "# psl-shell: what differs from /etc/psl/desktop/shell.conf\n");
	for (size_t i = 0; i < NKEYS; i++) {
		if (!keys[i].user) {
			continue;
		}
		key_get(&settings, &keys[i], value, sizeof(value));
		key_get(&base, &keys[i], old, sizeof(old));
		if (strcmp(value, old) != 0) {
			n += (size_t)snprintf(text + n, sizeof(text) - n, "%s=%s\n", keys[i].name, value);
		}
	}
	if (user_file[0] && !write_file(user_file, text)) {
		perror("psl-shell: the settings cannot be written");
	}
}

static void
save_later(void)
{
	dirty = true;
	ui_timer_stop(&save_timer);
	save_timer = ui_timer(1, save, NULL);
}

void
settings_flush(void)
{
	if (dirty) {
		ui_timer_stop(&save_timer);
		save(NULL);
	}
}

void
settings_send(void)
{
	struct sm_out *m = ui_msg("set");
	sm_str(m, "pointing", settings.pointing);
	sm_str(m, "pinch", settings.pinch);
	sm_str(m, "window_size", settings.window_size);
	ui_send(m);
	m = ui_msg("immersion");
	sm_num(m, "value", settings.immersion);
	ui_send(m);
}

void
settings_changed(void)
{
	ui_language(settings.language);
	settings_send();
	shell_changed(CH_SETTINGS);
	save_later();
}

void
settings_immersion(double value, bool last)
{
	if (fabs(value - settings.immersion) > 1e-9) {
		settings.immersion = value;
		shell_changed(CH_SETTINGS);
		struct panel *control = panel_find("control");
		if (!control || !control->on) {
			feedback_immersion(value);
		}
		dirty = true;
	}
	if (last && dirty) {
		save_later();
	}
}

static void
start(void)
{
	base = (struct settings){.pointing = "eyes", .pinch = "standard", .window_size = "large", .language = "auto", .keyboard = "auto"};
	const char *etc = getenv("PSL_SHELL_CONF"), *dir = getenv("XDG_CONFIG_HOME"), *home = getenv("HOME");
	load(&base, etc && etc[0] ? etc : "/etc/psl/desktop/shell.conf", false);
	settings = base;
	if (dir && dir[0] == '/') {
		snprintf(user_file, sizeof(user_file), "%s/psl-desktop/shell.conf", dir);
	} else if (home && home[0] == '/') {
		snprintf(user_file, sizeof(user_file), "%s/.config/psl-desktop/shell.conf", home);
	}
	if (user_file[0]) {
		load(&settings, user_file, true);
	}
	ui_language(settings.language);
}

static bool
action(const char *name, const char *by)
{
	(void)by;
	if (strcmp(name, "pointing") != 0) {
		return false;
	}
	bool head = !strcmp(settings.pointing, "eyes");
	copy_str(settings.pointing, sizeof(settings.pointing), head ? "head" : "eyes");
	settings_changed();
	toast_icon(head ? "head" : "eye", head ? T("Pointing with the head", "用头指向") : T("Pointing with the eyes", "用眼睛指向"));
	return true;
}

// set <key> <value>
static bool
command(int argc, char **argv)
{
	if (argc < 2 || argc > 3 || strcmp(argv[0], "set") != 0) {
		return false;
	}
	for (size_t i = 0; i < NKEYS; i++) {
		if (keys[i].user && !strcmp(keys[i].name, argv[1])) {
			if (key_set(&settings, &keys[i], argc == 3 ? argv[2] : "")) {
				settings_changed();
			} else {
				fprintf(stderr, "psl-shell: %s cannot be set to %s\n", argv[1], argc == 3 ? argv[2] : "nothing");
			}
			return true;
		}
	}
	fprintf(stderr, "psl-shell: there is no setting %s\n", argv[1]);
	return true;
}

const struct part part_settings = {.name = "settings", .start = start, .action = action, .command = command};
