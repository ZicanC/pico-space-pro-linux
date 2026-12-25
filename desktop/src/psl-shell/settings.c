// SPDX-License-Identifier: BSL-1.0
/*
 * settings.c - the settings of the shell (05-shell.md 7): /etc/psl/desktop/shell.conf gives the defaults,
 * ~/.config/psl-desktop/shell.conf holds what the user has changed.
 *
 * In the settings application this is a copy: changes go to the shell of the session with "psl-spacectl shell set", and
 * the file is read again when that shell has written it.
 */
#define _GNU_SOURCE
#include "shell.h"

#include "../shell-proto/shell_proto.h"

#include <errno.h>
#include <glib/gstdio.h>
#include <libgen.h>
#include <math.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/inotify.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

struct settings settings;
static struct settings base; // the defaults
static char user_file[512];
static int save_timer;
static bool dirty;

static bool remote;           // this is the settings application
static struct settings told;  // what the shell knows, the message on its way included
static struct settings holds; // the same without it
static bool telling, refused; // a message is on its way; the last one was not taken
static double told_t;         // when it knew the last change
static int reload_timer, look_timer;

enum key_kind
{
	K_CHOICE, // one of the words in choices
	K_TEXT,
	K_NUMBER, // 0 ... 1
	K_METRES, // 0.30 ... 1.0; what is nearer or farther counts as that (3.8)
	K_BOOL,
	K_SECONDS, // 0 ... 3600
	K_EYES,    // the result of a calibration (4.6), or nothing
};
static const struct key
{
	const char *name;
	enum key_kind kind;
	size_t offset, size;
	const char *choices;
	bool user; // may be changed by the user, is written to the file
} keys[] = { // the settings application tells its changes in this order: environment before immersion
#define F(field) offsetof(struct settings, field), sizeof(((struct settings *)0)->field)
    {"pointing", K_CHOICE, F(pointing), "eyes,head", true},
    {"pinch", K_CHOICE, F(pinch), "light,standard,firm", true},
    {"window_size", K_CHOICE, F(window_size), "large,medium,small", true},
    {"motion", K_BOOL, F(motion), NULL, true},
    {"environment", K_CHOICE, F(environment), "none,lake,clouds,night,studio", true},
    {"immersion", K_NUMBER, F(immersion), NULL, true},
    {"picture", K_CHOICE, F(picture), "window,view", true},
    {"dnd", K_BOOL, F(dnd), NULL, true},
    {"language", K_CHOICE, F(language), "auto,zh,en", true},
    {"keyboard", K_CHOICE, F(keyboard), "auto,asked", true},
    {"typing", K_CHOICE, F(typing), "auto,zh,en", true},
    {"keyboard_distance", K_METRES, F(keyboard_distance), NULL, true},
    {"dock", K_TEXT, F(dock), NULL, true},
    {"hidden", K_TEXT, F(hidden), NULL, true},
    {"sizes", K_TEXT, F(sizes), NULL, true},
    {"eyes", K_EYES, F(eyes), NULL, true},
    {"lock_after", K_SECONDS, F(lock_after), NULL, true},
    {"setup", K_BOOL, F(setup), NULL, true},
    {"first", K_TEXT, F(first), NULL, false},
    {"hide", K_TEXT, F(hide), NULL, false},
    {"names_zh", K_TEXT, F(names_zh), NULL, false},
#undef F
};
#define NKEYS (sizeof(keys) / sizeof(keys[0]))

// For the horizontal and for the vertical direction: degrees, and two factors. psl-spaced takes no others either.
static bool
eyes_ok(const char *text)
{
	double v[6] = {0};
	int end = 0;
	if (text[0] && (sscanf(text, "%lf,%lf,%lf,%lf,%lf,%lf%n", &v[0], &v[1], &v[2], &v[3], &v[4], &v[5], &end) != 6 || text[end])) {
		return false;
	}
	for (int i = 0; i < 6; i++) {
		if (!(fabs(v[i]) <= (i % 3 ? 0.35 : 15))) {
			return false;
		}
	}
	return true;
}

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
	case K_NUMBER:
	case K_METRES: {
		char *end;
		double v = strtod(value, &end);
		if (k->kind == K_METRES && isfinite(v)) {
			v = fmin(fmax(v, 0.3), 1);
		}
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
	case K_SECONDS: {
		char *end;
		long v = strtol(value, &end, 10);
		if (end == value || *end || v < 0 || v > 3600) {
			return false;
		}
		*(int *)(void *)at = (int)v;
		return true;
	}
	case K_EYES:
		if (strlen(value) >= k->size || !eyes_ok(value)) {
			return false;
		}
		copy_str(at, k->size, value);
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
	case K_EYES:
	case K_TEXT: copy_str(out, size, at); break;
	case K_SECONDS: snprintf(out, size, "%d", *(const int *)(const void *)at); break;
	case K_NUMBER:
	case K_METRES: snprintf(out, size, "%.4g", *(const double *)(const void *)at); break;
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
	dirty = user_file[0] && !write_file(user_file, text);
	if (dirty) { // tried again with the next change, or at the end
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

const struct settings *
settings_defaults(void)
{
	return &base;
}

static bool with_head;

void
settings_with_head(bool on)
{
	if (with_head != on) {
		with_head = on;
		settings_send();
	}
}

void
settings_send(void)
{
	struct sm_out *m = ui_msg("set");
	sm_str(m, "pointing", with_head ? "head" : settings.pointing);
	sm_str(m, "pinch", settings.pinch);
	sm_str(m, "window_size", settings.window_size);
	sm_int(m, "motion", settings.motion);
	sm_str(m, "environment", settings.environment);
	sm_int(m, "physical_keyboard", status.has_keyboard);
	sm_str(m, "eyes", settings.eyes);
	sm_int(m, "lock_after", lock_has_pin() ? settings.lock_after : -1);
	sm_num(m, "keyboard_distance", settings.keyboard_distance);
	ui_send(m);
	m = ui_msg("immersion");
	sm_num(m, "value", settings.immersion);
	ui_send(m);
}

/*
 * The settings application.
 */

#define LOOK_AGAIN 2.0 // seconds: is the shell there again?

static void tell(void);
static void look(void *data);

static void
status_got(int st, const char *out, void *data)
{
	(void)st;
	(void)data;
	if (refused && strstr(out, "\nshell connected=1")) {
		refused = false;
		shell_changed(CH_SETTINGS);
	} else if (refused && !look_timer) {
		look_timer = ui_timer(LOOK_AGAIN, look, NULL);
	}
}

static void
look(void *data)
{
	(void)data;
	look_timer = 0;
	if (refused && !ui_spawn((const char *const[]){"psl-spacectl", "status", NULL}, status_got, NULL)) {
		look_timer = ui_timer(LOOK_AGAIN, look, NULL);
	}
}

// The change is taken back, and settings_failed() until the shell is there again or has taken another one.
static void
not_taken(const struct settings *instead)
{
	refused = true;
	settings = told = *instead;
	ui_language(settings.language);
	if (!look_timer) {
		look_timer = ui_timer(LOOK_AGAIN, look, NULL);
	}
}

static void
tell_done(int st, const char *out, void *data)
{
	(void)out;
	(void)data;
	telling = false;
	told_t = ui_now();
	if (!WIFEXITED(st) || WEXITSTATUS(st) != 0) {
		not_taken(&holds);
	}
	shell_changed(CH_SETTINGS | CH_APPS);
	tell();
}

// One change after the other. What is dragged changes faster than it can be told: only where it is by then is told.
static void
tell(void)
{
	static char text[2200], value[2048], old[2048];
	for (size_t i = 0; !telling && i < NKEYS; i++) {
		key_get(&settings, &keys[i], value, sizeof(value));
		key_get(&told, &keys[i], old, sizeof(old));
		if (!keys[i].user || !strcmp(value, old)) {
			continue;
		}
		snprintf(text, sizeof(text), "set %s %s", keys[i].name, value);
		holds = told;
		telling = ui_spawn((const char *const[]){"psl-spacectl", "shell", text, NULL}, tell_done, NULL);
		refused = false;
		if (telling) {
			key_set(&told, &keys[i], value);
			if (!strcmp(keys[i].name, "environment")) {
				told.immersion = settings.immersion; // psl-shell changes it by itself, in the same way
			}
		} else {
			not_taken(&holds);
		}
		return;
	}
}

static struct stat file_read; // the file as it was when it was read

static void
read_again(void *data)
{
	(void)data;
	reload_timer = 0;
	lock_look(); // the PIN is a file in this folder, too
	if (telling || ui_now() - told_t < 1.5) { // the shell writes its file a second after a change
		reload_timer = ui_timer(0.5, read_again, NULL);
		return;
	}
	struct stat now = {0};
	stat(user_file, &now);
	if (now.st_ino == file_read.st_ino && !memcmp(&now.st_mtim, &file_read.st_mtim, sizeof(now.st_mtim))) {
		return; // it was another one in this folder, as spaces.conf. What has been changed here a moment ago is not in this one yet
	}
	file_read = now;
	struct settings s = base;
	load(&s, user_file, true);
	if (memcmp(&s, &settings, sizeof(s)) != 0) {
		settings = told = s;
		ui_language(settings.language);
		shell_changed(CH_SETTINGS | CH_APPS);
	}
}

static void
on_file(int fd, short revents, void *data)
{
	(void)revents;
	(void)data;
	char buf[4096] __attribute__((aligned(__alignof__(struct inotify_event))));
	while (read(fd, buf, sizeof(buf)) > 0) {
	}
	if (!reload_timer) {
		reload_timer = ui_timer(0.1, read_again, NULL);
	}
}

static void
watch_file(void)
{
	char dir[sizeof(user_file)];
	copy_str(dir, sizeof(dir), user_file);
	g_mkdir_with_parents(dirname(dir), 0755); // nothing may have been changed so far
	stat(user_file, &file_read);
	int fd = inotify_init1(IN_NONBLOCK | IN_CLOEXEC);
	if (fd < 0 || !user_file[0] || inotify_add_watch(fd, dir, IN_MOVED_TO | IN_CLOSE_WRITE | IN_DELETE) < 0) {
		fprintf(stderr, "psl-shell: changes of %s are not noticed: %s\n", user_file, strerror(errno));
		return;
	}
	ui_watch(fd, POLLIN, on_file, NULL);
}

void
settings_remote(void)
{
	remote = true;
}

bool
settings_failed(void)
{
	return refused;
}

void
settings_changed(void)
{
	if (remote) {
		ui_language(settings.language);
		shell_changed(CH_SETTINGS);
		tell();
		return;
	}
	ui_language(settings.language);
	spaces_take(); // before psl-spaced knows it
	settings_send();
	shell_changed(CH_SETTINGS);
	save_later();
}

// 6.6: with (nearly) no immersion there would be nothing to see of a scenery. And without one it is how dark the room is: when the
// scenery is switched off, it goes back to what it was before.
void
settings_environment(const char *name)
{
	static double before_it;
	double *before = space_here() ? &space_here()->before : &before_it;
	bool was = strcmp(settings.environment, "none") != 0, on = strcmp(name, "none") != 0;
	copy_str(settings.environment, sizeof(settings.environment), name);
	if (!status_no_scenery()) {
		if (!was && on) {
			*before = settings.immersion;
		}
		settings.immersion = was && !on ? *before : on && settings.immersion < 0.1 ? 0.5 : settings.immersion;
	}
	settings_changed();
}

void
settings_immersion(double value, bool last)
{
	if (fabs(value - settings.immersion) > 1e-9) {
		settings.immersion = value;
		spaces_take();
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
	base = (struct settings){.pointing = "eyes", .pinch = "standard", .window_size = "large", .motion = true, .environment = "none",
	                         .picture = "window", .language = "auto", .keyboard = "auto", .typing = "auto",
	                         .keyboard_distance = 0.45, .lock_after = 5};
	const char *etc = getenv("PSL_SHELL_CONF");
	load(&base, etc && etc[0] ? etc : "/etc/psl/desktop/shell.conf", false);
	settings = base;
	config_path(user_file, sizeof(user_file), "shell.conf");
	if (user_file[0]) {
		load(&settings, user_file, true);
	}
	if (remote) {
		told = settings;
		watch_file();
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
			struct settings s = settings;
			if (!key_set(&s, &keys[i], argc == 3 ? argv[2] : "")) {
				fprintf(stderr, "psl-shell: %s cannot be set to %s\n", argv[1], argc == 3 ? argv[2] : "nothing");
			} else if (!strcmp(argv[1], "environment")) {
				settings_environment(s.environment);
			} else {
				settings = s;
				settings_changed();
			}
			return true;
		}
	}
	return false; // there is no such setting: main.c says so, without the digits of a PIN
}

const struct part part_settings = {.name = "settings", .start = start, .action = action, .command = command};
