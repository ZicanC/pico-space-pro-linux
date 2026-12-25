// SPDX-License-Identifier: BSL-1.0
/*
 * picture.c - pictures of the window in use, or of everything in view (05-shell.md 8.8 and 9.3). psl-spaced writes what
 * there is to see into a file; here it becomes a PNG in the folder for pictures. One at a time.
 */
#define _GNU_SOURCE
#include "shell.h"

#include "../shell-proto/shell_proto.h"

#include <glib.h>
#include <glob.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define FADED 1.0     // seconds after "shown on=0", which comes when the panel begins to fade: it is gone, and the windows are as always (3.11)
#define PATIENCE 20.0 // psl-spaced draws the whole view with the CPU, and that of an emulator is slow
#define LAST 3.0      // seconds: when psl-shell ends, a picture that is being saved still gets so long

static struct
{
	bool busy, view;
	bool asked;              // psl-spaced draws the whole view
	const struct panel *way; // it is in the way and has to go first
	double until;            // so long it may take
	int timer;
	unsigned n;
	char raw[256]; // what psl-spaced writes
	char folder[384], path[512], part[520]; // the PNG; its name until it is whole
	bool read, written;
} job;

// In a folder that only this user can see, and that is gone after the session.
static const char *
raw_folder(void)
{
	const char *rt = getenv("XDG_RUNTIME_DIR");
	return rt ? rt : "/tmp";
}

// The PPM file of psl-spaced, or NULL.
static cairo_surface_t *
ppm_read(const char *path)
{
	static uint8_t row[3 * 8192];
	unsigned w = 0, h = 0, max = 0;
	FILE *f = fopen(path, "rbe");
	if (!f) {
		return NULL;
	}
	bool ok = fscanf(f, "P6 %5u %5u %5u", &w, &h, &max) == 3 && fgetc(f) != EOF && w && h && w <= 8192 && h <= 8192 && max == 255;
	cairo_surface_t *s = cairo_image_surface_create(CAIRO_FORMAT_RGB24, ok ? (int)w : 1, ok ? (int)h : 1);
	uint8_t *data = cairo_image_surface_get_data(s);
	ok = ok && data;
	for (unsigned y = 0; ok && y < h; y++) {
		uint32_t *out = (uint32_t *)(void *)(data + y * (size_t)cairo_image_surface_get_stride(s));
		ok = fread(row, 3, w, f) == w;
		for (unsigned x = 0; x < w; x++) {
			out[x] = (uint32_t)row[3 * x] << 16 | (uint32_t)row[3 * x + 1] << 8 | row[3 * x + 2];
		}
	}
	fclose(f);
	if (!ok) {
		cairo_surface_destroy(s);
		return NULL;
	}
	cairo_surface_mark_dirty(s);
	return s;
}

static void
find_folder(void)
{
	const char *dir = getenv("XDG_PICTURES_DIR"), *home = getenv("HOME");
	if (dir && dir[0] == '/') {
		copy_str(job.folder, sizeof(job.folder), dir);
	} else {
		snprintf(job.folder, sizeof(job.folder), "%s/Pictures", home ? home : "");
	}
}

// A name that is not in use yet, in the folder for pictures.
static void
name_it(void)
{
	const char *what = job.view ? "view" : "window";
	char when[32];
	find_folder();
	time_t t = time(NULL);
	struct tm now;
	localtime_r(&t, &now);
	strftime(when, sizeof(when), "%Y-%m-%d-%H%M%S", &now);
	g_mkdir_with_parents(job.folder, 0755);
	snprintf(job.path, sizeof(job.path), "%s/%s-%s.png", job.folder, what, when);
	for (int i = 2; i < 100 && access(job.path, F_OK) == 0; i++) {
		snprintf(job.path, sizeof(job.path), "%s/%s-%s-%d.png", job.folder, what, when, i);
	}
	snprintf(job.part, sizeof(job.part), "%s.part", job.path);
}

static void
failed(void)
{
	job.busy = job.asked = false;
	ui_timer_stop(&job.timer);
	unlink(job.raw);
	toast_icon("warning", job.view ? T("The picture of the whole view could not be taken", "没有取到整个视野的画面")
	                               : T("The picture of the window could not be fetched", "没有取到窗口的画面"));
}

// In the background: a few million pixels take a moment. The PNG gets its name when it is whole: psl-shell may end before.
static void
convert(void *data)
{
	(void)data;
	cairo_surface_t *s = ppm_read(job.raw);
	job.read = s != NULL;
	job.written = s && cairo_surface_write_to_png(s, job.part) == CAIRO_STATUS_SUCCESS && rename(job.part, job.path) == 0;
	if (s && !job.written) {
		unlink(job.part); // the disk is full
	}
	cairo_surface_destroy(s);
}

static void
converted(void *data)
{
	(void)data;
	if (!job.read) {
		failed();
		return;
	}
	job.busy = false;
	unlink(job.raw);
	if (!job.written) {
		toast_icon("warning", T("The folder for pictures cannot be written", "图片文件夹写不进去"));
		return;
	}
	char text[640], *name = g_path_get_basename(job.folder);
	snprintf(text, sizeof(text), T("Saved as %s/%s", "已存为 %s/%s"), name, strrchr(job.path, '/') + 1);
	g_free(name);
	toast_icon("camera", text);
}

static void
save(void)
{
	name_it();
	in_background(convert, converted, NULL);
}

/*
 * A window: psl-spacectl fetches it.
 */

static void
window_dumped(int st, const char *out, void *data)
{
	(void)data;
	if (WIFEXITED(st) && WEXITSTATUS(st) == 0) {
		save();
	} else if (strstr(out, "no picture")) {
		job.busy = false;
		toast_icon("camera", T("This window shows nothing yet", "这个窗口还没有画面"));
	} else {
		failed();
	}
}

/*
 * The whole view: psl-spaced is asked for it with a message.
 */

static void
view_late(void *data)
{
	(void)data;
	job.timer = 0;
	failed();
}

static void
view_ask(void *data)
{
	(void)data;
	struct sm_out *m = ui_msg("picture");
	sm_str(m, "file", job.raw);
	ui_send(m);
	job.asked = true;
	job.timer = ui_timer(PATIENCE, view_late, NULL);
}

static void
view_wait(void *data)
{
	(void)data;
	if (!job.way->on) {
		job.timer = ui_timer(FADED, view_ask, NULL);
	} else if (ui_now() < job.until) {
		job.timer = ui_timer(0.02, view_wait, NULL);
	} else {
		view_late(NULL);
	}
}

static void
message(const struct sm_msg *m)
{
	const char *file = sm_get_or(m, "file", "");
	if (!strcmp(m->verb, "hello") && job.asked) {
		failed(); // the psl-spaced that was asked has ended
	} else if (!strcmp(m->verb, "picture") && job.asked && !strcmp(file, job.raw)) {
		job.asked = false;
		ui_timer_stop(&job.timer);
		if (sm_int_or(m, "ok", 0)) {
			save();
		} else {
			fprintf(stderr, "psl-shell: no picture of the view: %s\n", sm_get_or(m, "why", "?"));
			failed();
		}
	} else if (!strcmp(m->verb, "picture") && strstr(file, "/psl-shell-picture-")) {
		unlink(file); // too late
	}
}

void
picture_take(const char *what, struct panel *in_the_way)
{
	const struct win *w = win_focused();
	bool view = !strcmp(what, "view");
	if (job.busy) {
		if (job.view) {
			toast_icon("camera", T("The last picture is not ready yet", "上一张还没有存好"));
		}
		return;
	}
	if (!view && !w) {
		toast_icon("camera", T("There is no window to take a picture of", "没有可以截屏的窗口"));
		return;
	}
	job.busy = true;
	job.view = view;
	snprintf(job.raw, sizeof(job.raw), "%s/psl-shell-picture-%u.ppm", raw_folder(), ++job.n);
	if (!view) {
		if (!ui_spawn((const char *const[]){"psl-spacectl", "dump", w->id, job.raw, NULL}, window_dumped, NULL)) {
			failed();
		}
	} else if (in_the_way && in_the_way->on) {
		job.way = in_the_way;
		job.until = ui_now() + PATIENCE;
		panel_hide(in_the_way);
		view_wait(NULL);
	} else {
		view_ask(NULL);
	}
}

void
picture_end(void)
{
	if (job.busy && !background_end(LAST) && job.part[0]) {
		unlink(job.part); // the thread ends with this program
	}
	if (job.busy) {
		unlink(job.raw);
	}
}

static void
remove_all(const char *folder, const char *names)
{
	char pattern[600];
	glob_t old;
	snprintf(pattern, sizeof(pattern), "%s/%s", folder, names);
	if (glob(pattern, GLOB_NOSORT, NULL, &old) == 0) {
		for (size_t i = 0; i < old.gl_pathc; i++) {
			unlink(old.gl_pathv[i]);
		}
		globfree(&old);
	}
}

// What a psl-shell that has crashed has left.
static void
start(void)
{
#define N "[0-9]"
#define WHEN N N N N "-" N N "-" N N "-" N N N N N N
	remove_all(raw_folder(), "psl-shell-picture-*");
	find_folder();
	remove_all(job.folder, "window-" WHEN "*.png.part");
	remove_all(job.folder, "view-" WHEN "*.png.part");
}

static bool
action(const char *name, const char *by)
{
	(void)by;
	if (strcmp(name, "screenshot") != 0) {
		return false;
	}
	picture_take(settings.picture, NULL);
	return true;
}

// screenshot [window|view]
static bool
command(int argc, char **argv)
{
	const char *what = argc == 2 ? argv[1] : settings.picture;
	if (argc > 2 || strcmp(argv[0], "screenshot") != 0 || (argc == 2 && strcmp(what, "window") != 0 && strcmp(what, "view") != 0)) {
		return false;
	}
	picture_take(what, NULL);
	return true;
}

// It has been locked, or the first use has begun, before the turn of the picture had come: now there would only be the pad on it.
static void
changed(unsigned what)
{
	if ((what & CH_MODE) && shell_mode != MODE_OPEN && job.timer && !job.asked) {
		ui_timer_stop(&job.timer);
		job.busy = false;
	}
}

const struct part part_picture = {.name = "picture", .start = start, .action = action, .command = command, .changed = changed, .message = message};
