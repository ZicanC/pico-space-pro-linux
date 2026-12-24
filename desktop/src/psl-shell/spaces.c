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
static bool copy_old; // shell.conf said something else at the start: psl-shell had crashed, or somebody has changed a file
static int last_id;   // a new space gets a higher number than this

static const struct built_in
{
	const char *kind, *en, *zh, *environment;
	double immersion;
} built_in[] = {
    {"default", "Default", "默认空间", "none", 0},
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
 * Names that the user has typed, or somebody has written into the file.
 */

// One line of at most SPACE_NAME characters, without blanks around it. "": nothing of it can be seen.
static void
clean(char out[sizeof(spaces[0].name)], const char *text)
{
	char *valid = g_utf8_make_valid(text, -1);
	size_t n = 0, shown = 0;
	int chars = 0;
	for (const char *c = valid; *c && chars < SPACE_NAME; c = g_utf8_next_char(c)) {
		gunichar u = g_utf8_get_char(c);
		GUnicodeType type = g_unichar_type(u);
		bool blank = g_unichar_isspace(u) || type == G_UNICODE_CONTROL || type == G_UNICODE_LINE_SEPARATOR ||
		             type == G_UNICODE_PARAGRAPH_SEPARATOR;
		if (blank && !n) {
			continue;
		}
		n += (size_t)g_unichar_to_utf8(blank ? ' ' : u, out + n);
		shown = g_unichar_isgraph(u) ? n : shown;
		chars++;
	}
	out[shown] = 0;
	g_free(valid);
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
		bool own = !built_in_find(value); // of the others there is one each
		for (int i = 0; i < nspaces; i++) {
			own = own || (&spaces[i] != s && !strcmp(spaces[i].kind, value));
		}
		copy_str(s->kind, sizeof(s->kind), own ? "own" : value);
	} else if (!strcmp(key, "name")) {
		if (!g_utf8_validate(value, -1, NULL)) {
			return false;
		}
		clean(s->name, value);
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

// <number>.<key>=<value>; its first line makes a space. When nobody knows its kind it counts as one that the user has added:
// then it is not lost.
static bool
read_line(char *line)
{
	char *key = NULL, *value = strchr(line, '=');
	long id = strtol(line, &key, 10);
	struct space *s = space_find((int)id);
	bool fresh = !s;
	if (!value || *key != '.' || id < 1 || id > MAX_SPACE_ID || (fresh && nspaces == MAX_SPACES)) {
		return false;
	}
	*value++ = 0;
	if (fresh) {
		s = &spaces[nspaces];
		*s = (struct space){.id = (int)id, .kind = "own", .environment = "none"};
		copy_str(s->dock, sizeof(s->dock), settings_defaults()->dock);
	}
	bool ok = set(s, key + 1, value);
	nspaces += fresh && ok;
	return ok;
}

// Not the one of a space that has been deleted, as long as there are others: psl-spaced still knows how the user stood in there,
// and a new one begins without that (3.12).
static int
free_id(void)
{
	do {
		last_id = last_id % MAX_SPACE_ID + 1;
	} while (space_find(last_id));
	return last_id;
}

// One of them has to be the default space: that is where everything goes that has no other place.
static void
put_default(void)
{
	nspaces -= nspaces == MAX_SPACES;
	struct space s = {.id = free_id(), .kind = "default", .environment = "none"};
	copy_str(s.dock, sizeof(s.dock), settings_defaults()->dock);
	memmove(&spaces[1], &spaces[0], (size_t)nspaces++ * sizeof(spaces[0]));
	spaces[0] = s;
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
		line[strcspn(line, "\r")] = 0;
		n++;
		if (!line[0] || line[0] == '#') {
			continue;
		}
		if (!strncmp(line, "current=", 8)) {
			space_now = atoi(line + 8);
		} else if (!strncmp(line, "last=", 5)) {
			last_id = atoi(line + 5);
			last_id = last_id > 0 && last_id <= MAX_SPACE_ID ? last_id : 0;
		} else if (!read_line(line)) {
			fprintf(stderr, "psl-shell: %s line %d is left out\n", file, n);
		}
	}
	free(text);
	if (nspaces && !space_default()) {
		put_default();
	}
	return nspaces > 0;
}

static void
save(void *data)
{
	(void)data;
	static char text[MAX_SPACES * (sizeof(struct space) + 160) + 128];
	ui_timer_stop(&save_timer);
	size_t n = (size_t)snprintf(text, sizeof(text), "# psl-shell: the parallel spaces\ncurrent=%d\n", space_now);
	if (last_id) {
		n += (size_t)snprintf(text + n, sizeof(text) - n, "last=%d\n", last_id);
	}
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
	dirty = file[0] && !write_file(file, text);
	if (dirty) { // tried again with the next change, or at the end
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

// Whether the settings are others than those of this space.
static bool
differs(const struct space *s, bool with_immersion)
{
	return strcmp(s->environment, settings.environment) != 0 || strcmp(s->dock, settings.dock) != 0 ||
	       (with_immersion && fabs(s->immersion - settings.immersion) > 1e-9);
}

void
spaces_take(void)
{
	struct space *s = space_here();
	if (!s || !differs(s, true)) {
		return;
	}
	bool at_once = differs(s, false);
	copy_str(s->environment, sizeof(s->environment), settings.environment);
	copy_str(s->dock, sizeof(s->dock), settings.dock);
	s->immersion = settings.immersion;
	if (env_find(s->environment) >= 0) {
		copy_str(s->last, sizeof(s->last), s->environment);
	}
	at_once ? spaces_save() : spaces_save_later();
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
	panels_call_off();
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
	if (other || copy_old) {
		copy_old = false;
		settings_changed();
	}
}

/*
 * More of them, and fewer (9.11).
 */

// The first scenery that no space has; when there is none it begins again from the front.
static const char *
free_scenery(void)
{
	int best = 0, least = MAX_SPACES;
	for (int i = 0; i < env_count(); i++) {
		int users = 0;
		for (int k = 0; k < nspaces; k++) {
			users += !strcmp(spaces[k].environment, env_info(i)->id);
		}
		if (users < least) {
			best = i;
			least = users;
		}
	}
	return env_info(best)->id;
}

static void
new_name(struct space *s)
{
	bool taken = true;
	for (int n = 1; taken; n++) {
		snprintf(s->name, sizeof(s->name), n > 1 ? "%s %d" : "%s", T("New space", "新空间"), n);
		taken = false;
		for (int i = 0; i < nspaces; i++) {
			taken = taken || !strcmp(space_name(&spaces[i]), s->name);
		}
	}
}

struct space *
space_add(void)
{
	if (nspaces == MAX_SPACES) {
		return NULL;
	}
	struct space *s = &spaces[nspaces];
	*s = (struct space){.id = free_id(), .kind = "own", .immersion = 0.5};
	new_name(s);
	copy_str(s->environment, sizeof(s->environment), free_scenery());
	copy_str(s->dock, sizeof(s->dock), settings.dock);
	begin(s);
	nspaces++;
	spaces_save();
	shell_changed(CH_SPACES);
	return s;
}

void
space_rename(struct space *s, const char *name)
{
	const struct built_in *b = built_in_find(s->kind);
	char text[sizeof(s->name)];
	clean(text, name);
	if (!text[0] || !strcmp(text, space_name(s))) {
		return; // one that is called as it was at first goes on following the language
	}
	copy_str(s->name, sizeof(s->name), b && !strcmp(text, T(b->en, b->zh)) ? "" : text);
	spaces_save();
	shell_changed(CH_SPACES);
}

void
space_delete(struct space *s)
{
	const struct space *to = space_default();
	int id = s->id;
	if (s == to) {
		return;
	}
	if (id == space_now) {
		space_go(to->id);
	}
	wins_leave_space(id, to->id); // as long as it is known
	apps_leave_space(id, to->id);
	last_id = id > last_id ? id : last_id;
	memmove(s, s + 1, (size_t)(&spaces[--nspaces] - s) * sizeof(*s));
	spaces_save();
	shell_changed(CH_SPACES);
}

/*
 * The part.
 */

static void
start(void)
{
	config_path(file, sizeof(file), "spaces.conf");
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
	const struct space *s = space_here() ? space_here() : space_default();
	copy_old = differs(s, true);
	give(s);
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
	char *end;
	long id = strtol(argv[1], &end, 10);
	bool number = !*end && id >= 1 && id <= MAX_SPACE_ID;
	const struct space *s = by ? &spaces[(at + by + nspaces) % nspaces] : number ? space_find((int)id) : NULL;
	if (s) {
		space_go(s->id);
	} else {
		fprintf(stderr, "psl-shell: there is no space %s\n", argv[1]);
	}
	return true;
}

const struct part part_spaces = {.name = "spaces", .start = start, .command = command};
