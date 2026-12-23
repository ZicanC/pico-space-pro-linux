// SPDX-License-Identifier: BSL-1.0
/*
 * spaces.c - parallel spaces (desktop/docs/05-shell.md 3.12, 7): which there are, what each of them remembers, and the change
 * from one to another. The panel with them is in spaces_panel.c. psl-spaced knows nothing but their numbers.
 *
 * ~/.config/psl-desktop/spaces.conf holds them. settings.environment, settings.immersion and settings.dock are always those of
 * the space in view: whoever changes them need not know about spaces. shell.conf has a copy, for the settings application.
 */
#define _GNU_SOURCE
#include "../psl-spaced/environment.h"
#include "../shell-proto/shell_proto.h"
#include "shell.h"

#include <glib.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define SAVE_AFTER 1.0 // s, when nothing changes any more: a slider that is dragged, the crown that is turned

struct space spaces[MAX_SPACES];
int nspaces, space_now;

static char file[512];
static int save_timer;
static bool dirty;

static const struct built_in
{
	const char *kind, *en, *zh, *environment;
	double immersion;
} built_in[] = {
    {"default", "Default space", "默认空间", "none", 0},
    {"viewing", "Cinema", "观影空间", "studio", 1},
    {"meditation", "Meditation", "冥想空间", "lake", 1},
    {"productivity", "Workspace", "创作空间", "clouds", 0.5},
};
#define NBUILT_IN ((int)(sizeof(built_in) / sizeof(built_in[0])))

static const struct built_in *
built_in_find(const char *kind)
{
	for (int i = 0; i < NBUILT_IN; i++) {
		if (!strcmp(built_in[i].kind, kind)) {
			return &built_in[i];
		}
	}
	return NULL;
}

struct space *
space_find(int id)
{
	for (int i = 0; id && i < nspaces; i++) {
		if (spaces[i].id == id) {
			return &spaces[i];
		}
	}
	return NULL;
}

struct space *
space_here(void)
{
	return space_find(space_now);
}

struct space *
space_default(void)
{
	for (int i = 0; i < nspaces; i++) {
		if (!strcmp(spaces[i].kind, "default")) {
			return &spaces[i];
		}
	}
	return NULL;
}

const char *
space_name(const struct space *s)
{
	const struct built_in *b = built_in_find(s->kind);
	return s->name[0] ? s->name : b ? T(b->en, b->zh) : T("New space", "新空间");
}

/*
 * The file.
 */

static bool
scenery_ok(const char *name)
{
	return !strcmp(name, "none") || env_find(name) >= 0;
}

// What is not in the file: as if the scenery had been chosen without immersion.
static void
begin(struct space *s)
{
	s->before = 0;
	copy_str(s->last, sizeof(s->last), env_find(s->environment) >= 0 ? s->environment : env_info(0)->id);
}

static bool
set(struct space *s, const char *key, const char *value)
{
	char *end;
	double v;
	if (!strcmp(key, "kind")) {
		bool taken = false; // there is one of each kind, but for those that the user has added
		for (int i = 0; i < nspaces; i++) {
			taken = taken || (&spaces[i] != s && !strcmp(spaces[i].kind, value));
		}
		if (strcmp(value, "own") != 0 && (taken || !built_in_find(value))) {
			return false;
		}
		copy_str(s->kind, sizeof(s->kind), value);
	} else if (!strcmp(key, "name")) {
		if (!g_utf8_validate(value, -1, NULL) || g_utf8_strlen(value, -1) > SPACE_NAME) {
			return false;
		}
		copy_str(s->name, sizeof(s->name), value);
	} else if (!strcmp(key, "environment")) {
		if (!scenery_ok(value)) {
			return false;
		}
		copy_str(s->environment, sizeof(s->environment), value);
	} else if (!strcmp(key, "immersion")) {
		v = strtod(value, &end);
		if (end == value || *end || !(v >= 0 && v <= 1)) {
			return false;
		}
		s->immersion = v;
	} else if (!strcmp(key, "dock")) {
		copy_str(s->dock, sizeof(s->dock), value);
	} else {
		return false;
	}
	return true;
}

// <number>.<key>=<value>; its first line makes a space.
static bool
read_line(char *line)
{
	char *key = NULL, *value = strchr(line, '=');
	long id = strtol(line, &key, 10);
	if (!value || *key != '.' || id < 1 || id > MAX_SPACE_ID) {
		return false;
	}
	*value++ = 0;
	struct space *s = space_find((int)id);
	if (!s && nspaces < MAX_SPACES) {
		s = &spaces[nspaces++];
		*s = (struct space){.id = (int)id, .environment = "none"};
		copy_str(s->dock, sizeof(s->dock), settings_defaults()->dock);
	}
	return s && set(s, key + 1, value);
}

static bool
load(void)
{
	char *text = file[0] ? read_file(file, 65536) : NULL;
	int n = 0;
	nspaces = space_now = 0;
	for (char *next = text; next && *next;) {
		char *line = next;
		next += strcspn(next, "\n");
		if (*next) {
			*next++ = 0;
		}
		n++;
		if (!line[0] || line[0] == '#') {
			continue;
		}
		if (!strncmp(line, "current=", 8)) {
			space_now = atoi(line + 8);
		} else if (!read_line(line)) {
			fprintf(stderr, "psl-shell: %s line %d is left out\n", file, n);
		}
	}
	free(text);
	for (int i = nspaces - 1; i >= 0; i--) {
		if (!spaces[i].kind[0]) {
			memmove(&spaces[i], &spaces[i + 1], (size_t)(--nspaces - i) * sizeof(spaces[0]));
		}
	}
	if (!space_default()) {
		nspaces = 0;
	}
	return nspaces > 0;
}

static void
save(void *data)
{
	(void)data;
	static char text[MAX_SPACES * (sizeof(struct space) + 160) + 128];
	ui_timer_stop(&save_timer);
	dirty = false;
	size_t n = (size_t)snprintf(text, sizeof(text), "# psl-shell: the parallel spaces\ncurrent=%d\n", space_now);
	for (int i = 0; i < nspaces; i++) {
		const struct space *s = &spaces[i];
		n += (size_t)snprintf(text + n, sizeof(text) - n, "%d.kind=%s\n", s->id, s->kind);
		if (s->name[0]) {
			n += (size_t)snprintf(text + n, sizeof(text) - n, "%d.name=%s\n", s->id, s->name);
		}
		n += (size_t)snprintf(text + n, sizeof(text) - n, "%d.environment=%s\n%d.immersion=%.4g\n", s->id, s->environment, s->id,
		                      s->immersion);
		if (strcmp(s->dock, settings_defaults()->dock) != 0) {
			n += (size_t)snprintf(text + n, sizeof(text) - n, "%d.dock=%s\n", s->id, s->dock);
		}
	}
	if (file[0] && !write_file(file, text)) {
		perror("psl-shell: spaces.conf cannot be written");
	}
}

void
spaces_save(void)
{
	save(NULL);
}

void
spaces_save_later(void)
{
	dirty = true;
	ui_timer_stop(&save_timer);
	save_timer = ui_timer(SAVE_AFTER, save, NULL);
}

void
spaces_flush(void)
{
	if (dirty) {
		save(NULL);
	}
}

/*
 * The one in view.
 */

void
spaces_take(void)
{
	struct space *s = space_here();
	if (!s) {
		return;
	}
	bool more = strcmp(s->environment, settings.environment) != 0 || strcmp(s->dock, settings.dock) != 0;
	bool differs = more || fabs(s->immersion - settings.immersion) > 1e-9;
	copy_str(s->environment, sizeof(s->environment), settings.environment);
	copy_str(s->dock, sizeof(s->dock), settings.dock);
	s->immersion = settings.immersion;
	if (env_find(s->environment) >= 0) {
		copy_str(s->last, sizeof(s->last), s->environment);
	}
	if (more) {
		spaces_save();
	} else if (differs) {
		spaces_save_later();
	}
}

static void
give(const struct space *s)
{
	space_now = s->id;
	copy_str(settings.environment, sizeof(settings.environment), s->environment);
	copy_str(settings.dock, sizeof(settings.dock), s->dock);
	settings.immersion = s->immersion;
	shell_changed(CH_SPACES | CH_WINS | CH_APPS);
}

static void
tell(int id)
{
	struct sm_out *m = ui_msg("space");
	sm_int(m, "id", id);
	ui_send(m);
}

void
space_go(int id)
{
	const struct space *s = space_find(id);
	if (!s || id == space_now) {
		return;
	}
	give(s);
	spaces_save();
	tell(id);
	settings_changed();
	toast_icon("spaces", space_name(s));
}

void
spaces_hello(int told)
{
	const struct space *s = told ? space_find(told) : space_here();
	s = s ? s : space_default();
	bool other = s->id != space_now;
	if (other) {
		give(s);
		spaces_save();
	}
	if (told != s->id) {
		tell(s->id);
	}
	if (other) {
		settings_changed();
	}
}

/*
 * The part.
 */

static void
start(void)
{
	const char *dir = getenv("XDG_CONFIG_HOME"), *home = getenv("HOME");
	if (dir && dir[0] == '/') {
		snprintf(file, sizeof(file), "%s/psl-desktop/spaces.conf", dir);
	} else if (home && home[0] == '/') {
		snprintf(file, sizeof(file), "%s/.config/psl-desktop/spaces.conf", home);
	}
	if (!load()) {
		// So far there was only one space, or the file is gone: what the settings say is for the first one.
		nspaces = NBUILT_IN;
		for (int i = 0; i < NBUILT_IN; i++) {
			struct space *s = &spaces[i];
			*s = (struct space){.id = i + 1, .immersion = i ? built_in[i].immersion : settings.immersion};
			copy_str(s->kind, sizeof(s->kind), built_in[i].kind);
			copy_str(s->environment, sizeof(s->environment), i ? built_in[i].environment : settings.environment);
			copy_str(s->dock, sizeof(s->dock), i ? settings_defaults()->dock : settings.dock);
		}
	}
	for (int i = 0; i < nspaces; i++) {
		begin(&spaces[i]);
	}
	give(space_here() ? space_here() : space_default());
}

// space next | previous | <number>
static bool
command(int argc, char **argv)
{
	if (argc != 2 || strcmp(argv[0], "space") != 0) {
		return false;
	}
	int by = !strcmp(argv[1], "next") ? 1 : !strcmp(argv[1], "previous") ? -1 : 0;
	int at = (int)(space_here() - spaces);
	const struct space *s = by ? &spaces[(at + by + nspaces) % nspaces] : space_find(atoi(argv[1]));
	if (s) {
		space_go(s->id);
	} else {
		fprintf(stderr, "psl-shell: there is no space %s\n", argv[1]);
	}
	return true;
}

const struct part part_spaces = {.name = "spaces", .start = start, .command = command};
