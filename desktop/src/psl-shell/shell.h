// SPDX-License-Identifier: BSL-1.0
/*
 * shell - what the parts of psl-shell share: applications, windows, the state of the system, the
 * settings, and what one part offers to the others. desktop/docs/05-shell.md 7, 9 and 10.
 */
#ifndef PSL_SHELL_H
#define PSL_SHELL_H

#include "ui.h"

#include <stdbool.h>
#include <stdint.h>
#include <time.h>

/*
 * Applications (apps.c).
 */

#define MAX_APPS 256
struct app
{
	char id[64];     // name of the .desktop file without its ending, or the name in launcher.conf
	char name[96];   // in the language in use
	char exec[512];  // command line for sh -c, without field codes
	char icon[256];  // a PNG or SVG file, or ""
	char app_id[64]; // the app_id its windows are expected to report, or ""
	int w, h;        // size of its next window
	bool hidden;     // taken off the library by the user, or listed in hide=
	bool starting;   // opened, its window has not come up yet
};
extern struct app apps[MAX_APPS]; // in the order of the library
extern int napps;

struct app *app_find(const char *id);
// Opens the application, or brings it to the front when it has a window. from: the panel the user acted on, or NULL.
void app_open(struct app *a, const char *from);
void app_open_new(struct app *a, const char *from); // always a new window
void app_hide(struct app *a, bool hidden);          // on the library
bool app_pinned(const struct app *a);               // in the dock
void app_pin(struct app *a, bool pinned);
int app_pins(struct app **out, int max); // in the order of the dock

/*
 * Windows (wins.c): what psl-spaced and sway say about them.
 */

#define MAX_WINS 16
struct win
{
	bool used;
	char id[32];     // window id at psl-spaced; its workspace is desk-<id>
	char output[64];
	char app[64];    // id of the application it was opened with, or ""
	char title[128];
	double w, h;     // dp
	bool visible, min, locked, only, focus;
	unsigned long order; // the window that was opened or had the focus last has the highest
};
extern struct win wins[MAX_WINS];

struct win *win_find(const char *id);
struct win *win_focused(void); // or NULL
int win_count(void);           // windows that have come up, also minimised ones
int win_of_app(const struct app *a, struct win **out, int max); // newest first
const char *win_name(const struct win *w); // name of the application, or the title
void win_raise(struct win *w, const char *from);
void win_minimise(struct win *w);
void win_lock(struct win *w, bool on);
void win_only(struct win *w, bool on);
void win_close(struct win *w); // asks the application; after 5 s asks the user whether to end it
bool wins_message(const struct sm_msg *m); // main.c: "window", "gone", "resize"; true: nobody else needs it

/*
 * State of the system (status.c). has_*: there is something that can be shown or changed.
 */

struct status
{
	struct tm now; // local time, changes once a minute
	bool has_battery, charging;
	int battery; // percent
	bool has_wifi, wifi_on;
	bool wifi_fixed;  // this user may not switch it
	int wifi_bars;    // 0 ... 3
	char wifi_name[64]; // or ""
	bool has_network;   // there is some way out, also by cable
	bool has_volume, muted;
	double volume; // 0 ... 1
	bool has_light;
	double light;  // 0 ... 1
	bool has_keyboard; // a real one is connected (5.7)
	char surroundings[8]; // whether psl-spaced can draw a scenery: "yes", "no", "cpu" (6.6); "": it has not said
	bool preparing;       // the one that is chosen is still being computed
};
extern struct status status;
void status_set_volume(double v);
void status_set_light(double v);
void status_set_wifi(bool on);
void status_surroundings(const char *can, bool preparing); // psl-spaced has said it
const char *status_no_scenery(void);                       // why nothing would be seen of a scenery, or NULL
const char *status_scenery(const char *name);              // what is written below the one that is chosen

// The line with time, battery and wifi in the middle of the library and of the dock: draws it centred at cx, cy and
// declares it as region "status" with a hit area of hw x hh.
void status_capsule(struct panel *p, cairo_t *cr, double cx, double cy, double hw, double hh);

/*
 * Settings (settings.c, 05-shell.md 7).
 */

struct settings
{
	char pointing[8];     // "eyes", "head"
	char pinch[12];       // "light", "standard", "firm"
	char window_size[8];  // "large", "medium", "small"
	bool motion;          // windows and panels fade and slide to their places
	double immersion;
	char environment[16]; // "none", or the name of a scenery (6.6)
	char picture[8];      // what is taken a picture of: "window", "view"
	bool dnd;
	char language[8];     // "auto", "zh", "en"
	char keyboard[8];     // "auto": comes up in a text field when there is no real one; "asked": only when it is called
	char typing[8];       // letters are pinyin: "zh"; or not: "en"; "auto": when the shell speaks Chinese (9.8)
	char dock[1024];      // applications in the dock, separated by commas
	char hidden[1024];    // applications taken off the library
	char first[1024];     // applications that come first on the library (only from /etc)
	char hide[2048];      // applications that are never shown (only from /etc)
	char names_zh[2048];  // app=name, separated by commas: what they are called in Chinese (only from /etc)
	char sizes[2048];     // app=WxH, separated by commas: size of the last window
};
extern struct settings settings;
void settings_changed(void); // call it after changing a field: writes the file a moment later, tells psl-spaced and the parts
void settings_environment(const char *name); // the user has chosen it: with almost no immersion there would be nothing to see
// For main.c: tells psl-spaced all of them (after a connection); psl-spaced says that the immersion has changed, last:
// it has come to rest and is to be saved.
void settings_send(void);
void settings_immersion(double value, bool last);
void settings_flush(void); // writes the file now when there is something to write
// For the settings application: psl-shell keeps the settings. Changes are told to it, and what it writes is read again.
// Call it before the parts are started. settings_failed(): it has not taken the last change, and is not there again yet.
void settings_remote(void);
bool settings_failed(void);

/*
 * The parts. main.c calls these hooks of every part, in the order of its table.
 */

enum // what has changed
{
	CH_APPS = 1,     // the list, or hidden, pinned, starting
	CH_WINS = 2,
	CH_STATUS = 4,
	CH_SETTINGS = 8, // also the language
	CH_NOTES = 16,   // the list of notifications, or the number of unread ones
};
struct part // leave out what is not needed
{
	const char *name;
	void (*start)(void);             // creates its panels
	void (*changed)(unsigned what);  // CH_ bits
	bool (*action)(const char *name, const char *by); // 05-shell.md 8.3 "action"; true: done, do not ask the others
	bool (*command)(int argc, char **argv);           // the words of "cmd"; true: it was for this part
	void (*message)(const struct sm_msg *m);          // "hello", "safety", "picture": all parts get them
	void (*shots)(const char *dir);  // offline: pictures of its panels with made-up data
};
extern const struct part part_apps, part_wins, part_status, part_settings, part_picture; // no panels
extern const struct part part_library, part_dock, part_control, part_tasks, part_notes, part_bars, part_menu, part_dialog,
    part_feedback, part_palm, part_keyboard;
extern const struct part part_prefs; // the settings application, instead of all panels
void shell_changed(unsigned what); // the parts are told before the loop sleeps

// Offline: made-up applications, windows and state, the same for all parts (sample.c).
void sample_fill(void);

/*
 * What the parts offer to each other.
 */

// Panels by name ("library", "control", "tasks", "notes"): from as in panel_show().
void shell_open(const char *panel, const char *from);
void shell_close(const char *panel);
void shell_toggle(const char *panel, const char *from);

struct menu_item
{
	char id[32];
	char text[96];
	const char *icon; // or NULL
	bool faint;       // not available
	bool red;
};
// Opens a menu at a point (dp) of a panel. One menu at a time. chosen gets the id of the item; the menu is closed then.
void menu_open(const char *parent, double x, double y, bool above, const struct menu_item *items, int n,
               void (*chosen)(const char *id, void *data), void *data);
void menu_close(void);

// Asks a question. answer gets the number of the button (0: the first), or -1 when the question went away. One
// question at a time; others wait.
void dialog_ask(const char *title, const char *text, const char *const buttons[], int n, int red,
                void (*answer)(int button, void *data), void *data);
// The matter has settled itself: takes back the question with this data. Its answer gets -1.
void dialog_withdraw(const void *data);
void power_open(void); // the panel to shut down or restart

void toast(const char *text);              // a line for 3 s; replaces the one before
void toast_icon(const char *icon, const char *text);
extern void (*toast_instead)(const char *text); // somebody else shows them, or NULL
void feedback_volume(void);                // shows the volume for 3 s, or says that there is none
void feedback_immersion(double value);

bool keyboard_on(void);
void keyboard_toggle(void);

int notes_unread(void);
void notes_open(const char *from); // the panel, everything counts as read then

// Takes a picture (picture.c): "window" of the window in use, "view" of everything in view (8.8). A panel that is in the way
// of the whole view (or NULL) goes away first.
void picture_take(const char *what, struct panel *in_the_way);
void picture_end(void); // after the loop

/*
 * An ordinary window with one panel in it (toplevel.c), for the settings application. false: it cannot be opened.
 */

bool toplevel_open(struct panel *p, const char *app_id, const char *title, double min_w, double min_h);
void toplevel_title(const char *title);

/*
 * sway (sway.c): one connection for commands, one for events.
 */

bool sway_start(void);           // false: there is no sway
void sway_command(const char *fmt, ...) __attribute__((format(printf, 1, 2)));

// Small helpers (util.c)
bool list_has(const char *list, const char *item);              // comma separated
void list_add(char *list, size_t size, const char *item);
void list_remove(char *list, const char *item);
void copy_str(char *dst, size_t size, const char *src);         // cuts at a UTF-8 boundary
char *read_file(const char *path, size_t max);                  // malloc, or NULL
bool write_file(const char *path, const char *text);            // through a temporary file and rename
// What takes long does not hold up the loop (work.c): work(data) runs in a thread, then done(data) in the loop. To be called
// from the loop: there the signals that end the program are blocked, and the thread does not take them away from it.
void in_background(void (*work)(void *data), void (*done)(void *data), void *data);
bool background_end(double seconds); // after the loop: waits for what is still being done; false: that takes longer

#endif
