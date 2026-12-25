// SPDX-License-Identifier: BSL-1.0
/*
 * apps.c - the applications (05-shell.md 10.2 and 10.3): the .desktop files and launcher.conf, their
 * icons, their order, which of them are hidden or in the dock, and opening them.
 */
#define _GNU_SOURCE
#include "sway.h"

#include "../shell-proto/shell_proto.h"

#include <dirent.h>
#include <glib.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/inotify.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#define DEFAULT_W 1280 // of a first window (10.3)
#define DEFAULT_H 720
#define MIN_SIDE 64 // of a window in launcher.conf and in the settings
#define MAX_SIDE 8192
#define SETTLE 1.0      // s without a change before the list is read again
#define SETTLE_MAX 5.0  // s, but not later than this
#define LOOK_AGAIN 10.0 // s after that: a big package brings its icons a while after its .desktop file, or is still writing them
#define SHOW_WAIT 15.0  // s, longer than psl-spaced waits for something to show in a new window
#define MAX_DIRS 16
#define SETTINGS "psl-settings"
#define TERMINAL "psl-terminal" // our script that starts foot

struct app apps[MAX_APPS];
int napps;

// What this shell knows better than the .desktop file (10.3).
static const struct own
{
	const char *id;
	int w, h; // 0: nothing special
	bool fixed;
	const char *exec, *script; // the command of the file, and what is run in its place, from the folder of our scripts
} owns[] = {
    {.id = "foot", .exec = "foot", .script = TERMINAL},
    {.id = "netsurf", .w = 1440, .h = 896, .exec = "/usr/bin/netsurf", .script = "psl-browser"},
    {.id = SETTINGS, .w = 900, .h = 600, .fixed = true},
};

struct entry // while the list is made
{
	struct app app;
	char icon[256]; // as it is written in the file
	int w, h;       // without what the user has changed
	bool launcher;  // only in launcher.conf
};
static struct entry *list;
static int nlist;
static GHashTable *seen; // ids an earlier directory has given a meaning, also those that are not shown

static struct size
{
	int w, h;
} sizes[MAX_APPS]; // of apps[], without what the user has changed
static bool read_chinese;
static int reload_timer, again_timer;
static double dirty_since;

static void reload(void *data);

void
copy_line(char *dst, size_t size, const char *src)
{
	char *valid = g_utf8_make_valid(src, -1);
	copy_str(dst, size, valid);
	g_free(valid);
	for (char *c = dst; *c; c++) {
		if ((unsigned char)*c < 32 || *c == 127) {
			*c = ' ';
		}
	}
}

/*
 * Directories: those of the XDG base directory specification, the user's own first.
 */

static char data_dirs[MAX_DIRS][256];
static int ndata_dirs;

static void
add_data_dir(const char *dir, size_t len)
{
	if (len > 0 && len < sizeof(data_dirs[0]) && dir[0] == '/' && ndata_dirs < MAX_DIRS) {
		memcpy(data_dirs[ndata_dirs], dir, len);
		data_dirs[ndata_dirs++][len] = 0;
	}
}

static void
find_data_dirs(void)
{
	ndata_dirs = 0;
	char own[256];
	const char *home = getenv("XDG_DATA_HOME"), *all = getenv("XDG_DATA_DIRS");
	int n = home && home[0] ? snprintf(own, sizeof(own), "%s", home) : snprintf(own, sizeof(own), "%s/.local/share", g_get_home_dir());
	add_data_dir(own, n > 0 && n < (int)sizeof(own) ? (size_t)n : 0);
	for (const char *p = all && all[0] ? all : "/usr/local/share:/usr/share"; *p;) {
		size_t len = strcspn(p, ":");
		add_data_dir(p, len);
		p += len;
		p += *p == ':';
	}
}

// Which launcher.conf counts: the same rule as in pkgs/psl-desktop/settings.sh. dir: where the user's own one is.
static void
launcher_path(char *path, size_t size, char *dir, size_t dir_size)
{
	const char *set = getenv("PSL_DESKTOP_LAUNCHER"), *conf = getenv("PSL_DESKTOP_CONFIG"), *xdg = getenv("XDG_CONFIG_HOME");
	const char *sys = getenv("PSL_DESKTOP_LAUNCHER_SYSTEM");
	if (conf && conf[0]) {
		snprintf(dir, dir_size, "%s", conf);
	} else if (xdg && xdg[0]) {
		snprintf(dir, dir_size, "%s/psl-desktop", xdg);
	} else {
		snprintf(dir, dir_size, "%s/.config/psl-desktop", g_get_home_dir());
	}
	snprintf(path, size, "%s/launcher.conf", dir);
	if (set && set[0]) {
		snprintf(path, size, "%s", set);
	} else if (access(path, R_OK) != 0) {
		snprintf(path, size, "%s", sys && sys[0] ? sys : "/etc/psl/desktop/launcher.conf");
	}
}

/*
 * Changes on the disk. A directory that does not exist yet is waited for in the nearest one that does.
 */

static int notify_fd = -1;
static struct
{
	int wd;
	char only[64]; // the name that matters in it, "": every name
} watched[32];
static int nwatched;

static void
watch_dir(const char *dir, const char *only)
{
	char path[512], name[64];
	copy_str(path, sizeof(path), dir);
	copy_str(name, sizeof(name), only);
	while (nwatched < (int)(sizeof(watched) / sizeof(watched[0]))) {
		int wd = inotify_add_watch(notify_fd, path[0] ? path : "/",
		                           IN_CREATE | IN_DELETE | IN_MOVED_FROM | IN_MOVED_TO | IN_CLOSE_WRITE | IN_DELETE_SELF | IN_ONLYDIR);
		if (wd >= 0) {
			watched[nwatched].wd = wd;
			copy_str(watched[nwatched++].only, sizeof(name), name);
			return;
		}
		char *slash = strrchr(path, '/');
		if (!slash || !path[0]) {
			return;
		}
		copy_str(name, sizeof(name), slash + 1);
		*slash = 0;
	}
}

static void
reload_later(void)
{
	double now = ui_now();
	dirty_since = reload_timer ? dirty_since : now;
	if (!reload_timer || now - dirty_since < SETTLE_MAX) {
		ui_timer_stop(&reload_timer);
		reload_timer = ui_timer(SETTLE, reload, &reload_timer);
	}
}

static void
on_notify(int fd, short revents, void *data)
{
	(void)revents;
	(void)data;
	char buf[4096] __attribute__((aligned(__alignof__(struct inotify_event))));
	ssize_t n = read(fd, buf, sizeof(buf));
	for (ssize_t at = 0; at + (ssize_t)sizeof(struct inotify_event) <= n;) {
		const struct inotify_event *e = (const struct inotify_event *)(const void *)(buf + at);
		at += (ssize_t)(sizeof(*e) + e->len);
		for (int i = 0; i < nwatched; i++) {
			bool named = e->len > 0 && !strcmp(e->name, watched[i].only);
			if (e->wd == watched[i].wd && (named || !watched[i].only[0] || !e->len)) {
				reload_later();
			}
		}
	}
}

static void
watch_begin(void)
{
	if (notify_fd >= 0) {
		ui_unwatch(notify_fd);
		close(notify_fd);
	}
	nwatched = 0;
	notify_fd = inotify_init1(IN_CLOEXEC | IN_NONBLOCK);
	if (notify_fd >= 0) {
		ui_watch(notify_fd, POLLIN, on_notify, NULL);
	}
}

/*
 * The command of a .desktop file. Its quoting is not that of a shell, and it has field codes for files that do not
 * exist here. What comes out is a line that sh -c takes apart into the same words.
 */

static void
add_word(GString *cmd, const char *word)
{
	static const char plain[] = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_@%+:,./-";
	if (cmd->len) {
		g_string_append_c(cmd, ' ');
	}
	if (word[0] && strspn(word, plain) == strlen(word)) {
		g_string_append(cmd, word);
		return;
	}
	g_string_append_c(cmd, '\'');
	for (const char *c = word; *c; c++) {
		if (*c == '\'') {
			g_string_append(cmd, "'\\''");
		} else {
			g_string_append_c(cmd, *c);
		}
	}
	g_string_append_c(cmd, '\'');
}

// One word with its field codes filled in.
static char *
fill_word(const char *word, const char *name, const char *file)
{
	GString *s = g_string_new(NULL);
	for (const char *c = word; *c; c++) {
		if (!strncmp(c, "%APPID%", 7)) {
			g_string_append(s, "%APPID%"); // psl-desktopctl fills it in
			c += 6;
		} else if (*c != '%') {
			g_string_append_c(s, *c);
		} else if (*++c == '%') {
			g_string_append_c(s, '%');
		} else if (*c == 'c') {
			g_string_append(s, name);
		} else if (*c == 'k') {
			g_string_append(s, file);
		} else if (!*c) {
			break;
		} // the others stand for files, or for nothing any more
	}
	return g_string_free(s, FALSE);
}

// Where one of our own scripts is. False: it is not there.
static bool
own_script(const char *name, char *path, size_t size)
{
	const char *dir = getenv("PSL_DESKTOP_LIB");
	return snprintf(path, size, "%s/%s", dir ? dir : "/usr/lib/psl-desktop", name) < (int)size && access(path, X_OK) == 0;
}

static bool
make_command(struct entry *e, const char *exec, const char *file, const char *dir, bool terminal)
{
	char **words;
	if (!g_shell_parse_argv(exec, NULL, &words, NULL)) {
		return false;
	}
	GString *cmd = g_string_new(NULL);
	if (dir[0]) {
		add_word(cmd, "env");
		add_word(cmd, "-C");
		add_word(cmd, dir);
	}
	if (terminal) {
		char path[256];
		add_word(cmd, own_script(TERMINAL, path, sizeof(path)) ? path : "foot");
		g_string_append(cmd, " --app-id %APPID% -T");
		add_word(cmd, e->app.name);
		add_word(cmd, "-e");
	}
	int n = 0;
	for (char **w = words; *w; w++) {
		if (!strcmp(*w, "%i")) {
			if (e->icon[0]) {
				add_word(cmd, "--icon");
				add_word(cmd, e->icon);
			}
			continue;
		}
		char *word = fill_word(*w, e->app.name, file);
		if (word[0] || !(*w)[0]) { // a word that was only a field code is gone
			add_word(cmd, word);
			n++;
		}
		g_free(word);
	}
	g_strfreev(words);
	bool ok = n > 0 && cmd->len < sizeof(e->app.exec);
	copy_str(e->app.exec, sizeof(e->app.exec), ok ? cmd->str : "");
	g_string_free(cmd, TRUE);
	return ok;
}

/*
 * One .desktop file.
 */

static struct entry *
entry_new(const char *id)
{
	if (nlist >= MAX_APPS) {
		fprintf(stderr, "psl-shell: too many applications, %s is left out\n", id);
		return NULL;
	}
	struct entry *e = &list[nlist++];
	memset(e, 0, sizeof(*e));
	copy_str(e->app.id, sizeof(e->app.id), id);
	e->w = DEFAULT_W;
	e->h = DEFAULT_H;
	return e;
}

// The escapes every value of a .desktop file may have. Others are left for the quoting of Exec.
static void
unescape(char *s)
{
	char *out = s;
	for (; *s; s++) {
		char c = *s;
		if (c == '\\' && s[1]) {
			switch (s[1]) {
			case 's': c = ' '; break;
			case 'n': c = '\n'; break;
			case 't': c = '\t'; break;
			case 'r': c = '\r'; break;
			case '\\': break;
			default: *out++ = c; c = s[1];
			}
			s++;
		}
		*out++ = c;
	}
	*out = 0;
}

struct keys // of the group [Desktop Entry]; they point into the text of the file
{
	char *type, *name, *exec, *try_exec, *icon, *wm_class, *dir, *only_in;
	int name_rank;
	bool no_display, hidden, terminal;
};

static void
take_key(struct keys *k, const char *key, char *value)
{
	static const char *const chinese[] = {"Name[zh]", "Name[zh_Hans]", "Name[zh_CN]"};
	const struct
	{
		const char *key;
		char **to;
	} texts[] = {{"Type", &k->type}, {"Exec", &k->exec}, {"TryExec", &k->try_exec}, {"Icon", &k->icon},
	             {"StartupWMClass", &k->wm_class}, {"Path", &k->dir}, {"OnlyShowIn", &k->only_in}};
	for (size_t i = 0; i < sizeof(texts) / sizeof(texts[0]); i++) {
		if (!strcmp(key, texts[i].key)) {
			*texts[i].to = value;
			return;
		}
	}
	int rank = strcmp(key, "Name") ? 0 : 1;
	for (int i = 0; i < 3 && ui_chinese(); i++) {
		rank = strcmp(key, chinese[i]) ? rank : i + 2;
	}
	if (rank > k->name_rank) {
		k->name_rank = rank;
		k->name = value;
	}
	bool yes = !strcmp(value, "true") || !strcmp(value, "1");
	k->no_display = strcmp(key, "NoDisplay") ? k->no_display : yes;
	k->hidden = strcmp(key, "Hidden") ? k->hidden : yes;
	k->terminal = strcmp(key, "Terminal") ? k->terminal : yes;
}

static void
read_keys(char *text, struct keys *k)
{
	bool in = false;
	for (char *next, *p = text; *p; p = next) {
		char *end = p + strcspn(p, "\r\n");
		next = end + strspn(end, "\r\n");
		*end = 0;
		if (*p == '[') {
			if (in) {
				return; // the groups after it are actions
			}
			in = !strcmp(p, "[Desktop Entry]");
			continue;
		}
		char *eq = strchr(p, '=');
		if (!in || *p == '#' || !eq) {
			continue;
		}
		char *key_end = eq;
		while (key_end > p && (key_end[-1] == ' ' || key_end[-1] == '\t')) {
			key_end--;
		}
		*key_end = 0;
		char *value = eq + 1 + strspn(eq + 1, " \t");
		unescape(value);
		take_key(k, p, value);
	}
}

static bool
can_run(const char *program)
{
	char *path = g_find_program_in_path(program);
	g_free(path);
	return path != NULL;
}

static bool
to_be_shown(const struct keys *k)
{
	return !strcmp(k->type, "Application") && k->exec[0] && !k->no_display && !k->hidden && !k->only_in[0] &&
	       (!k->try_exec[0] || can_run(k->try_exec));
}

// Whether an id can be used: a comma, an equals sign or the end of a line would break the lists in the settings, and
// psl-spaced writes the names of regions into JSON.
static bool
id_ok(const char *id)
{
	size_t n = strlen(id);
	for (size_t i = 0; i < n; i++) {
		if ((unsigned char)id[i] < 32 || id[i] == ',' || id[i] == '=') {
			return false;
		}
	}
	return n > 0 && n < sizeof(apps[0].id) && g_utf8_validate(id, (gssize)n, NULL);
}

static void
take_own(struct entry *e)
{
	const struct own *o = owns, *end = owns + sizeof(owns) / sizeof(owns[0]);
	while (o < end && strcmp(o->id, e->app.id) != 0) {
		o++;
	}
	if (o == end) {
		return;
	}
	e->w = o->w ? o->w : e->w;
	e->h = o->h ? o->h : e->h;
	e->app.fixed = o->fixed;
	char path[256];
	// A file of the user may say something else.
	if (o->script && !strcmp(e->app.exec, o->exec) && own_script(o->script, path, sizeof(path))) {
		GString *cmd = g_string_new(NULL);
		add_word(cmd, path);
		copy_str(e->app.exec, sizeof(e->app.exec), cmd->str);
		g_string_free(cmd, TRUE);
	}
}

static void
read_desktop_file(const char *path, const char *id)
{
	if (g_hash_table_contains(seen, id)) {
		return;
	}
	g_hash_table_add(seen, g_strdup(id));
	static char nothing[1];
	struct keys k = {.type = nothing, .name = nothing, .exec = nothing, .try_exec = nothing, .icon = nothing,
	                 .wm_class = nothing, .dir = nothing, .only_in = nothing};
	char *text = read_file(path, 1 << 20);
	if (text) {
		read_keys(text, &k);
	}
	bool usable = id_ok(id);
	struct entry *e = usable && to_be_shown(&k) ? entry_new(id) : NULL;
	if (e) {
		copy_line(e->app.name, sizeof(e->app.name), k.name[0] ? k.name : id);
		copy_str(e->icon, sizeof(e->icon), k.icon);
		// The file of NetSurf still says what its windows were called in an older edition.
		const char *class = !strcmp(k.wm_class, "NetSurf-bin") ? "netsurf-gtk3" : k.wm_class;
		copy_line(e->app.app_id, sizeof(e->app.app_id), k.terminal ? "" : class[0] ? class : id);
		usable = make_command(e, k.exec, path, k.dir, k.terminal);
		take_own(e);
		nlist -= !usable;
	}
	if (!usable) {
		fprintf(stderr, "psl-shell: %s cannot be used\n", path);
	}
	free(text);
}

// The id of a file in a directory below "applications" has the name of that directory in front.
static void
read_dir(const char *dir, const char *prefix, int depth)
{
	watch_dir(dir, "");
	DIR *d = opendir(dir);
	for (struct dirent *f; d && (f = readdir(d));) {
		char path[512], id[256];
		struct stat st;
		if (f->d_name[0] == '.' || snprintf(path, sizeof(path), "%s/%s", dir, f->d_name) >= (int)sizeof(path) || stat(path, &st) != 0) {
			continue;
		}
		if (S_ISDIR(st.st_mode)) {
			if (depth < 3 && snprintf(id, sizeof(id), "%s%s-", prefix, f->d_name) < (int)sizeof(id)) {
				read_dir(path, id, depth + 1);
			}
			continue;
		}
		size_t len = strlen(f->d_name);
		if (len > 8 && !strcmp(f->d_name + len - 8, ".desktop") && !S_ISFIFO(st.st_mode) && // reading a pipe would wait for ever
		    snprintf(id, sizeof(id), "%s%.*s", prefix, (int)len - 8, f->d_name) < (int)sizeof(id)) {
			read_desktop_file(path, id);
		}
	}
	if (d) {
		closedir(d);
	}
}

/*
 * launcher.conf: name|WxH|width in metres|command. The width belongs to the rules without the shell.
 */

static bool
parse_size(const char *text, int *w, int *h)
{
	int a, b, n = 0;
	if (sscanf(text, "%dx%d%n", &a, &b, &n) != 2 || text[n] || a < MIN_SIDE || a > MAX_SIDE || b < MIN_SIDE || b > MAX_SIDE) {
		return false;
	}
	*w = a < MOST_W ? a : MOST_W;
	*h = b < MOST_H ? b : MOST_H;
	return true;
}

static struct entry *
entry_find(const char *id)
{
	for (int i = 0; i < nlist; i++) {
		if (!strcmp(list[i].app.id, id)) {
			return &list[i];
		}
	}
	return NULL;
}

static void
take_launcher(char *name, const char *size, const char *cmd)
{
	if (!id_ok(name) || !cmd[0] || strlen(cmd) >= sizeof(apps[0].exec)) {
		fprintf(stderr, "psl-shell: launcher.conf: %s cannot be used\n", name);
		return;
	}
	// It replaces the command of an installed application with the same name.
	struct entry *e = entry_find(name);
	if (!e) {
		e = entry_new(name);
		if (!e) {
			return;
		}
		copy_line(e->app.name, sizeof(e->app.name), name);
		e->app.name[0] = g_ascii_toupper(e->app.name[0]);
		copy_str(e->icon, sizeof(e->icon), name);
		e->launcher = true;
	}
	copy_str(e->app.exec, sizeof(e->app.exec), cmd);
	parse_size(size, &e->w, &e->h);
	e->app.fixed = false; // that is another program now
}

static void
read_launcher(void)
{
	char path[512], dir[480];
	launcher_path(path, sizeof(path), dir, sizeof(dir));
	watch_dir(dir, "launcher.conf"); // the user may get one of their own
	char *text = read_file(path, 65536);
	char *slash = strrchr(path, '/');
	if (slash) {
		*slash = 0;
		watch_dir(path, slash + 1);
	}
	GHashTable *names = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, NULL);
	for (char *next, *p = text; p && *p; p = next) {
		char *end = p + strcspn(p, "\r\n");
		next = end + strspn(end, "\r\n");
		*end = 0;
		p += strspn(p, " \t");
		char *field[4] = {p};
		int n = 1;
		for (char *bar; n < 4 && (bar = strchr(field[n - 1], '|')); n++) {
			*bar = 0;
			field[n] = bar + 1;
		}
		if (*p != '#' && n == 4 && !g_hash_table_contains(names, p)) { // the first line of a name counts
			g_hash_table_add(names, g_strdup(p));
			take_launcher(p, field[1], field[3]);
		}
	}
	g_hash_table_destroy(names);
	free(text);
}

/*
 * Icons: every directory of every theme is looked through once for all the names that are wanted.
 */

struct found
{
	int score;
	char path[256];
};
static GHashTable *wanted; // name -> struct found

static void
want(const char *name)
{
	if (name[0] && !g_hash_table_contains(wanted, name)) {
		g_hash_table_insert(wanted, g_strdup(name), g_new0(struct found, 1));
	}
}

// Icon= is a name without an ending, but some files have one.
static void
icon_name(char out[256], const char *icon)
{
	copy_str(out, 256, icon);
	size_t len = strlen(out);
	if (len > 4 && (!strcmp(out + len - 4, ".png") || !strcmp(out + len - 4, ".svg") || !strcmp(out + len - 4, ".xpm"))) {
		out[len - 4] = 0;
	}
}

static void
offer(const char *dir, const char *file, int score)
{
	char name[256];
	size_t len = strlen(file);
	bool svg = len > 4 && !strcmp(file + len - 4, ".svg");
	if (len <= 4 || len >= sizeof(name) || (!svg && strcmp(file + len - 4, ".png") != 0)) {
		return;
	}
	memcpy(name, file, len - 4);
	name[len - 4] = 0;
	struct found *f = g_hash_table_lookup(wanted, name);
	score += svg ? 5000 : 0;
	if (f && score > f->score) {
		char path[sizeof(f->path)];
		if (snprintf(path, sizeof(path), "%s/%s", dir, file) < (int)sizeof(path)) {
			f->score = score;
			copy_str(f->path, sizeof(f->path), path);
		}
	}
}

// score: what the directories above say. A theme has directories like 48x48/apps, scalable/apps or apps/48.
static void
scan_icons(const char *dir, int score, int depth)
{
	DIR *d = opendir(dir);
	for (struct dirent *f; d && (f = readdir(d));) {
		char path[512];
		if (f->d_name[0] == '.' || snprintf(path, sizeof(path), "%s/%s", dir, f->d_name) >= (int)sizeof(path)) {
			continue;
		}
		int type = f->d_type;
		struct stat st;
		if (type == DT_UNKNOWN && lstat(path, &st) == 0) {
			type = S_ISDIR(st.st_mode) ? DT_DIR : DT_REG;
		}
		if (type != DT_DIR) { // links to directories are other names for what is seen anyway
			offer(dir, f->d_name, score);
			continue;
		}
		if (depth == 0 || !strcmp(f->d_name, "cursors")) {
			continue;
		}
		int size = atoi(f->d_name), more = 0;
		more += size > 0 ? (size > 1024 ? 1024 : size) * 2 : 0;
		more -= size > 0 && size < 32 ? 12000 : 0; // too small for an icon as big as ours: another theme may have more
		more += strcmp(f->d_name, "scalable") ? 0 : 3000;
		more += strcmp(f->d_name, "apps") ? 0 : 1;
		scan_icons(path, score + more, depth - 1);
	}
	if (d) {
		closedir(d);
	}
}

static void
scan_themes(const char *dir)
{
	char path[512];
	if (snprintf(path, sizeof(path), "%s/hicolor", dir) < (int)sizeof(path)) {
		scan_icons(path, 20000, 4);
	}
	DIR *d = opendir(dir);
	for (struct dirent *f; d && (f = readdir(d));) {
		if (f->d_name[0] != '.' && strcmp(f->d_name, "hicolor") != 0 &&
		    snprintf(path, sizeof(path), "%s/%s", dir, f->d_name) < (int)sizeof(path)) {
			scan_icons(path, 10000, 4);
		}
	}
	if (d) {
		closedir(d);
	}
}

static const char *
icon_found(const char *name)
{
	const struct found *f = g_hash_table_lookup(wanted, name);
	return f ? f->path : "";
}

// The icon of the installed application that a line of launcher.conf runs.
static const char *
icon_of_command(const char *cmd)
{
	char id[sizeof(apps[0].id)];
	size_t len = strcspn(cmd, " ");
	if (len >= sizeof(id)) {
		return "";
	}
	memcpy(id, cmd, len);
	id[len] = 0;
	const struct entry *e = entry_find(id);
	return e ? icon_found(e->icon) : "";
}

static void
find_icons(void)
{
	char name[256], small[270], path[512];
	wanted = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, g_free);
	for (int i = 0; i < nlist; i++) {
		icon_name(name, list[i].icon);
		snprintf(small, sizeof(small), "%s-symbolic", name);
		if (name[0] && !strchr(name, '/')) {
			want(name);
			want(small);
		}
	}
	for (int i = 0; i < ndata_dirs; i++) {
		if (snprintf(path, sizeof(path), "%s/icons", data_dirs[i]) < (int)sizeof(path)) {
			scan_themes(path);
		}
		if (snprintf(path, sizeof(path), "%s/pixmaps", data_dirs[i]) < (int)sizeof(path)) {
			scan_icons(path, 1, 0);
		}
	}
	for (int i = 0; i < nlist; i++) {
		struct entry *e = &list[i];
		icon_name(name, e->icon);
		snprintf(small, sizeof(small), "%s-symbolic", name);
		if (e->icon[0] == '/') {
			size_t len = strlen(e->icon);
			bool can = len > 4 && (!strcmp(e->icon + len - 4, ".png") || !strcmp(e->icon + len - 4, ".svg")) && access(e->icon, R_OK) == 0;
			copy_str(e->app.icon, sizeof(e->app.icon), can ? e->icon : "");
		} else {
			const char *found = icon_found(name)[0] ? icon_found(name) : icon_found(small);
			copy_str(e->app.icon, sizeof(e->app.icon), !found[0] && e->launcher ? icon_of_command(e->app.exec) : found);
		}
	}
	g_hash_table_destroy(wanted);
	wanted = NULL;
}

/*
 * What the settings say about the applications.
 */

// The entry id=... in a setting that is a list of them (sizes, names_zh), or NULL.
static char *
entry_of(char *set, const char *id, size_t *len)
{
	size_t n = strlen(id);
	for (char *p = set; *p;) {
		*len = strcspn(p, ",");
		if (*len > n && !strncmp(p, id, n) && p[n] == '=') {
			return p;
		}
		p += *len;
		p += *p == ',';
	}
	return NULL;
}

// The size the user has given to a window of this application; w and h stay as they are when there is none.
static void
last_size(const struct app *a, int *w, int *h)
{
	size_t len, n = strlen(a->id) + 1;
	const char *entry = a->fixed ? NULL : entry_of(settings.sizes, a->id, &len);
	char size[32];
	if (entry && len - n < sizeof(size)) {
		memcpy(size, entry + n, len - n);
		size[len - n] = 0;
		parse_size(size, w, h);
	}
}

static bool
is_hidden(const char *id)
{
	return list_has(settings.hidden, id) || list_has(settings.hide, id);
}

void
app_sized(struct app *a, int w, int h)
{
	int w0 = 0, h0 = 0;
	last_size(a, &w0, &h0);
	if ((w0 == w && h0 == h) || a->fixed || w < MIN_SIDE || h < MIN_SIDE || w > MAX_SIDE || h > MAX_SIDE) {
		return;
	}
	// The newest one is the last in the list; when it gets too long, the oldest ones go.
	char item[sizeof(a->id) + 32], *old;
	size_t len, n = (size_t)snprintf(item, sizeof(item), "%s=%dx%d", a->id, w, h);
	while ((old = entry_of(settings.sizes, a->id, &len)) || (strlen(settings.sizes) + n + 2 > sizeof(settings.sizes) && settings.sizes[0])) {
		old = old ? old : settings.sizes;
		char *rest = old + strcspn(old, ",");
		rest += *rest == ',';
		memmove(old, rest, strlen(rest) + 1);
	}
	len = strlen(settings.sizes);
	if (len > 0 && settings.sizes[len - 1] == ',') {
		settings.sizes[len - 1] = 0;
	}
	list_add(settings.sizes, sizeof(settings.sizes), item);
	a->w = w;
	a->h = h;
	settings_changed();
}

// The settings have changed, but the files have not.
static void
apply_settings(void)
{
	for (int i = 0; i < napps; i++) {
		struct app *a = &apps[i];
		int w = sizes[i].w, h = sizes[i].h;
		last_size(a, &w, &h);
		if (a->hidden != is_hidden(a->id)) {
			a->hidden = !a->hidden;
			shell_changed(CH_APPS);
		}
		a->w = w;
		a->h = h;
	}
}

// Adds an application to one of the lists, or takes it off.
static void
set_listed(char *set, size_t size, const struct app *a, bool on)
{
	if (list_has(set, a->id) == on) {
		return;
	}
	if (on) {
		list_add(set, size, a->id);
	} else {
		list_remove(set, a->id);
	}
	if (list_has(set, a->id) != on) {
		toast(T("There is no room for more applications", "放不下更多应用了"));
		return;
	}
	settings_changed();
	shell_changed(CH_APPS);
}

void
app_hide(struct app *a, bool hidden)
{
	set_listed(settings.hidden, sizeof(settings.hidden), a, hidden);
	a->hidden = is_hidden(a->id);
}

bool
app_pinned(const struct app *a)
{
	return list_has(settings.dock, a->id);
}

void
app_pin(struct app *a, bool pinned)
{
	set_listed(settings.dock, sizeof(settings.dock), a, pinned);
}

int
app_pins(struct app **out, int max)
{
	int n = 0;
	for (const char *p = settings.dock; *p && n < max;) {
		size_t len = strcspn(p, ",");
		char id[sizeof(apps[0].id)];
		if (len > 0 && len < sizeof(id)) {
			memcpy(id, p, len);
			id[len] = 0;
			struct app *a = app_find(id);
			if (a && !list_has(settings.hide, id)) { // what is not installed keeps its place in the settings
				out[n++] = a;
			}
		}
		p += len;
		p += *p == ',';
	}
	return n;
}

/*
 * The list.
 */

struct app *
app_find(const char *id)
{
	for (int i = 0; i < napps; i++) {
		if (!strcmp(apps[i].id, id)) {
			return &apps[i];
		}
	}
	return NULL;
}

struct app *
app_of_app_id(const char *app_id)
{
	for (int i = 0; i < napps && app_id[0]; i++) {
		if (!g_ascii_strcasecmp(apps[i].app_id, app_id)) {
			return &apps[i];
		}
	}
	for (int i = 0; i < napps && app_id[0]; i++) {
		if (!g_ascii_strcasecmp(apps[i].id, app_id)) {
			return &apps[i];
		}
	}
	return NULL;
}

// The place in settings.first, or a number behind all of them.
static int
first_rank(const char *id)
{
	int n = 0;
	size_t len = strlen(id);
	for (const char *p = settings.first; *p; n++) {
		size_t part = strcspn(p, ",");
		if (part == len && !strncmp(p, id, len)) {
			return n;
		}
		p += part;
		p += *p == ',';
	}
	return 1 << 20;
}

static int
compare(const void *pa, const void *pb)
{
	const struct app *a = &((const struct entry *)pa)->app, *b = &((const struct entry *)pb)->app;
	int ra = first_rank(a->id), rb = first_rank(b->id);
	if (ra != rb) {
		return ra - rb;
	}
	char *na = g_utf8_casefold(a->name, -1), *nb = g_utf8_casefold(b->name, -1);
	int d = strcoll(na, nb);
	g_free(na);
	g_free(nb);
	return d ? d : strcmp(a->id, b->id);
}

// The Chinese names that shell.conf has: many programs bring none, or one that does not say what they are for.
static void
rename_entries(void)
{
	for (int i = 0; read_chinese && i < nlist; i++) {
		struct app *a = &list[i].app;
		size_t len, n = strlen(a->id) + 1;
		const char *entry = entry_of(settings.names_zh, a->id, &len);
		if (entry && len > n) {
			char *name = g_strndup(entry + n, len - n);
			copy_line(a->name, sizeof(a->name), name);
			g_free(name);
		}
	}
}

static void
reload(void *data)
{
	bool looked_again = data == &again_timer;
	ui_timer_stop(&reload_timer);
	ui_timer_stop(&again_timer);
	list = calloc(MAX_APPS, sizeof(*list));
	if (!list) {
		return;
	}
	nlist = 0;
	seen = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, NULL);
	read_chinese = ui_chinese();
	watch_begin(); // before reading, so that nothing is missed in between
	find_data_dirs();
	for (int i = 0; i < ndata_dirs; i++) {
		char dir[300];
		if (snprintf(dir, sizeof(dir), "%s/applications", data_dirs[i]) < (int)sizeof(dir)) {
			read_dir(dir, "", 0);
		}
	}
	read_launcher();
	rename_entries();
	find_icons();
	qsort(list, (size_t)nlist, sizeof(*list), compare);
	bool changed = ui_icons_changed() || nlist != napps;
	for (int i = 0; i < nlist; i++) {
		struct app *a = &list[i].app;
		a->hidden = is_hidden(a->id);
		a->starting = app_find(a->id) && app_find(a->id)->starting;
		a->w = list[i].w;
		a->h = list[i].h;
		sizes[i] = (struct size){list[i].w, list[i].h};
		last_size(a, &a->w, &a->h);
		changed = changed || memcmp(a, &apps[i], sizeof(*a)) != 0;
	}
	// Only now: apps[] was needed above.
	for (int i = 0; i < nlist; i++) {
		apps[i] = list[i].app;
	}
	napps = nlist;
	free(list);
	list = NULL;
	g_hash_table_destroy(seen);
	if (changed) {
		shell_changed(CH_APPS);
	}
	if (data && !looked_again) {
		again_timer = ui_timer(LOOK_AGAIN, reload, &again_timer);
	}
}

/*
 * Opening (10.3).
 */

static struct opening
{
	bool used;
	bool up;       // the window is there, psl-desktopctl is about to end
	bool ended;    // the other way round: psl-spaced shows the window as soon as there is something in it
	int timer;     // set when ended: it does not wait for ever
	int space;     // in which it is to be
	char win[32];
	char from[32]; // the panel, or ""
	char app[64];
} openings[MAX_WINS];

// Only what comes up in the space that is in view looks as if it was opening.
static void
update_starting(const char *app)
{
	struct app *a = app_find(app);
	bool starting = false;
	for (int i = 0; i < MAX_WINS; i++) {
		const struct opening *o = &openings[i];
		starting = starting || (o->used && !o->up && o->space == space_now && !strcmp(o->app, app));
	}
	if (a && a->starting != starting) {
		a->starting = starting;
		shell_changed(CH_APPS);
	}
}

bool
app_opening(const char *win)
{
	for (int i = 0; i < MAX_WINS; i++) {
		if (openings[i].used && !openings[i].up && !openings[i].ended && (!win || !strcmp(openings[i].win, win))) {
			return true;
		}
	}
	return false;
}

const char *
app_awaits(const char *app)
{
	for (int i = 0; i < MAX_WINS; i++) {
		if (openings[i].used && !openings[i].up && !strcmp(openings[i].app, app)) {
			return openings[i].win;
		}
	}
	return NULL;
}

void
app_opened(const char *win)
{
	for (int i = 0; i < MAX_WINS; i++) {
		struct opening *o = &openings[i];
		if (o->used && !strcmp(o->win, win)) {
			o->up = true;
			o->used = !o->ended;
			ui_timer_stop(&o->timer);
			update_starting(o->app);
		}
	}
}

// psl-spaced is not there, or has forgotten the window: the icon can be clicked again.
static void
not_shown(void *data)
{
	struct opening *o = data;
	o->timer = 0;
	o->used = false;
	update_starting(o->app);
}

// Where the window is to come up, and in which space: the one from which it was asked for, whatever is in view by then.
static void
expect(const struct opening *o)
{
	struct sm_out *m = ui_msg("expect");
	sm_str(m, "id", o->win);
	if (o->from[0]) {
		sm_str(m, "from", o->from);
	}
	if (o->space) {
		sm_int(m, "space", o->space);
	}
	ui_send(m);
}

void
apps_expect(void)
{
	for (int i = 0; i < MAX_WINS; i++) {
		if (openings[i].used && !openings[i].up) {
			expect(&openings[i]);
		}
	}
}

void
apps_leave_space(int space, int to)
{
	for (int i = 0; i < MAX_WINS; i++) {
		if (openings[i].used && !openings[i].up && openings[i].space == space) {
			openings[i].space = to;
			expect(&openings[i]);
			update_starting(openings[i].app);
		}
	}
}

static void
failed(struct opening *o)
{
	const struct app *a = app_find(o->app);
	char text[200];
	snprintf(text, sizeof(text), T("%s did not open", "“%s”没能打开"), a ? a->name : o->app);
	toast_icon("warning", text);
	wins_forget_id(o->win);
}

static void
ended(int result, const char *out, void *data)
{
	(void)out;
	struct opening *o = data;
	int status = WIFEXITED(result) ? WEXITSTATUS(result) : -1;
	const struct app *a = app_find(o->app);
	struct win *w;
	o->ended = o->used = status == 0 && !o->up;
	if (o->ended) {
		o->timer = ui_timer(SHOW_WAIT, not_shown, o);
	} else if (status == 3 && a && win_of_app_any(a, &w, 1) > 0) {
		// It has told the program that runs already, and that one has opened nothing new, or a window beside its others.
		if (o->space == space_now) {
			win_fetch(w, o->from[0] ? o->from : NULL);
		}
		wins_forget_id(o->win);
	} else if (status != 0 && !win_find(o->win)) {
		failed(o);
	}
	update_starting(o->app);
	sway_refresh(); // wins.c has left some things alone in the meantime
}

void
app_open_new(struct app *a, const char *from)
{
	struct win *w;
	bool opening = false;
	for (int i = 0; i < MAX_WINS; i++) {
		struct opening *o = &openings[i];
		if (o->used && !o->up && !strcmp(o->app, a->id)) {
			opening = true;
			if (o->space != space_now) { // in another space: it comes here instead
				o->space = space_now;
				copy_str(o->from, sizeof(o->from), from ? from : "");
				expect(o);
			}
		}
	}
	if (opening) {
		update_starting(a->id);
		return;
	}
	if (!strcmp(a->id, SETTINGS) && win_of_app_any(a, &w, 1) > 0) {
		win_fetch(w, from); // it runs only once; no need to wait until it has said so
		return;
	}
	struct opening *o = NULL;
	for (int i = 0; i < MAX_WINS && !o; i++) {
		o = openings[i].used ? NULL : &openings[i];
	}
	if (!o || !wins_room()) {
		toast(T("Too many windows are open, counting all spaces. Close one first.", "所有空间里打开的窗口太多了，先关掉一个"));
		return;
	}
	*o = (struct opening){.used = true, .space = space_now};
	copy_str(o->app, sizeof(o->app), a->id);
	copy_str(o->from, sizeof(o->from), from ? from : "");
	wins_new_id(a->id, o->win);
	expect(o);
	char size[32];
	snprintf(size, sizeof(size), "%dx%d", a->w, a->h);
	// In the language of the shell. LC_ALL and LC_MESSAGES count for more than LANG and would keep it from working. LANGUAGE
	// says it once more: the start script of NetSurf takes LANG=zh_CN.UTF-8 for a language it does not have.
	const char *argv[] = {"env", "-u", "LC_ALL", "-u", "LC_MESSAGES", ui_chinese() ? "LANGUAGE=zh_CN" : "LANGUAGE=en", ui_app_locale(),
	                      "psl-desktopctl", "open", o->win, size, "--", a->exec, NULL};
	if (!ui_spawn(ui_app_locale() ? argv : argv + 7, ended, o)) {
		o->used = false;
		failed(o);
	}
	update_starting(a->id);
}

void
app_open(struct app *a, const char *from)
{
	struct win *w[MAX_WINS];
	int n = win_of_app(a, w, MAX_WINS);
	for (int i = 0; i < n; i++) {
		if (win_there(w[i])) { // not one that has just been closed
			win_raise(w[i], from);
			return;
		}
	}
	app_open_new(a, from);
}

/*
 * The part.
 */

static void
changed(unsigned what)
{
	static int space; // the one that was in view
	if ((what & CH_SPACES) && space != space_now) {
		space = space_now;
		for (int i = 0; i < napps; i++) {
			update_starting(apps[i].id);
		}
	}
	if (!(what & CH_SETTINGS)) {
		return;
	}
	if (ui_chinese() != read_chinese) {
		reload(NULL);
	} else {
		apply_settings();
	}
}

static void
start(void)
{
	reload(NULL);
}

// launch <application>
static bool
command(int argc, char **argv)
{
	if (argc != 2 || strcmp(argv[0], "launch") != 0) {
		return false;
	}
	struct app *a = app_find(argv[1]);
	if (a) {
		app_open(a, NULL);
	} else {
		char name[101], text[200];
		copy_str(name, sizeof(name), argv[1]);
		snprintf(text, sizeof(text), T("There is no application %s", "没有应用 %s"), name);
		toast(text);
	}
	return true;
}

const struct part part_apps = {.name = "apps", .start = start, .changed = changed, .command = command};
