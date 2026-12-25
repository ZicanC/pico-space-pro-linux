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
	bool fixed;      // that nobody can change (3.3)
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
void apps_expect(void); // for main.c: psl-spaced is connected and does not know what is opening
void apps_leave_space(int space, int to); // what is opening for this space comes up in another one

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
	bool in_field;   // its application had the cursor in a text field when it lost the focus
	int space;       // number of the space it belongs to (3.12), 0: psl-spaced has not been told any
	char host[32];   // the main window of its group (3.13), also in that window itself; "": it is alone
	int seat;        // in the group: -1 left or above, 0 the main window, 1 right or below
	bool stacked;    // the group stands one above the other
	unsigned long order; // the window that was opened or had the focus last has the highest
};
extern struct win wins[MAX_WINS]; // of all spaces

struct win *win_find(const char *id);
struct win *win_focused(void); // or NULL
bool win_here(const struct win *w); // it is in the space in view
int win_count(void);           // windows that have come up in the space in view, also minimised ones
int win_of_app(const struct app *a, struct win **out, int max);     // in the space in view, newest first
int win_of_app_any(const struct app *a, struct win **out, int max); // in all of them
const char *win_name(const struct win *w); // name of the application, or the title
void win_raise(struct win *w, const char *from);
void win_minimise(struct win *w);
void win_lock(struct win *w, bool on);
struct win *win_only_one(const struct win *w); // the one of its group that the focus view (3.9) is about, or NULL
void win_only(struct win *w);                  // the focus view begins, or ends when it is about one of its group
void win_close(struct win *w); // asks the application; after 5 s asks the user whether to end it
void wins_close(struct win *const list[], int n); // several at once: three or more only after a question
void win_to_space(struct win *w, int space); // with those it is together with
void wins_leave_space(int space, int to);    // all that are in it
void win_fetch(struct win *w, const char *from); // raises it; from another space it comes here before, and a message says so
void win_visit(struct win *w, const char *from); // the other way round: goes to its space, and raises it there
#define GROUP 3 // so many windows at most stand together
// The windows of its group in the order in which they stand, left to right or top to bottom. 1: it is alone.
// psl-spaced tells of one window after the other, so for a moment some of a group may be missing here.
int win_group(const struct win *w, struct win *out[GROUP]);
void win_join(struct win *w, const struct win *with); // with, or its group, stays where it is
void win_split(struct win *w);
void win_stack(struct win *w, bool on);
bool wins_message(const struct sm_msg *m); // main.c: "window", "gone", "resize"; true: the other parts do not get it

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

// The line with time, battery and wifi on the dock: draws it centred at cx, cy and declares it as region "status" with a hit
// area of hw x hh.
void status_capsule(struct panel *p, cairo_t *cr, double cx, double cy, double hw, double hh);
// The same on the library, with the date before the time: 44 high and status_day_width() wide, its hit area is hw x 56.
void status_day(struct panel *p, cairo_t *cr, double cx, double cy, double hw);
double status_day_width(void);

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
	double keyboard_distance; // m from the head when it comes up the next time (3.8). The user has moved it there
	char dock[1024];      // applications in the dock, separated by commas
	char hidden[1024];    // applications taken off the library
	char first[1024];     // applications that come first on the library (only from /etc)
	char hide[2048];      // applications that are never shown (only from /etc)
	char names_zh[2048];  // app=name, separated by commas: what they are called in Chinese (only from /etc)
	char sizes[2048];     // app=WxH, separated by commas: size of the last window
	char eyes[96];        // six numbers, separated by commas (4.6), or "": they have not been calibrated
	int lock_after;       // s without the headset on before it locks itself
	bool setup;           // the first use has not been finished yet
};
extern struct settings settings; // environment, immersion and dock are those of the space in view (spaces.c)
void settings_changed(void); // call it after changing a field: writes the file a moment later, tells psl-spaced and the parts
void settings_environment(const char *name); // the user has chosen it: with almost no immersion there would be nothing to see
// For main.c: tells psl-spaced all of them (after a connection); psl-spaced says that the immersion has changed, last:
// it has come to rest and is to be saved.
void settings_send(void);
void settings_immersion(double value, bool last);
void settings_flush(void); // writes the file now when there is something to write
void settings_with_head(bool on); // until the eyes are calibrated the head points, whatever the setting says (6.10)
const struct settings *settings_defaults(void); // those from /etc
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
	CH_SPACES = 32,  // which spaces there are, their names, or which one is in view
	CH_MODE = 64,    // shell_mode
};
struct part // leave out what is not needed
{
	const char *name;
	void (*start)(void);             // creates its panels
	void (*changed)(unsigned what);  // CH_ bits
	bool (*action)(const char *name, const char *by); // 05-shell.md 8.3 "action"; true: done, do not ask the others
	bool (*command)(int argc, char **argv);           // the words of "cmd"; true: it was for this part
	// "hello", "mode", "safety", "surroundings", "picture", "gone", "moved", "resize", "join", "action", "tap", "eyes", "worn": all get them
	void (*message)(const struct sm_msg *m);
	void (*shots)(const char *dir);  // offline: pictures of its panels with made-up data
};
extern const struct part part_apps, part_wins, part_status, part_settings, part_picture, part_mode, part_spaces; // no panels
extern const struct part part_library, part_dock, part_control, part_tasks, part_notes, part_bars, part_menu, part_dialog,
    part_feedback, part_palm, part_keyboard, part_spaces_panel, part_lock, part_setup, part_lesson;
extern const struct part part_prefs; // the settings application, instead of all panels
void shell_changed(unsigned what); // the parts are told before the loop sleeps

// Offline: made-up applications, windows and state, the same for all parts (sample.c).
void sample_fill(void);
void sample_group(int n); // the first two or three windows stand together; 0: none do, as after sample_fill()

/*
 * The three modes (mode.c, 6.8): as always, locked, the first use.
 */

enum mode
{
	MODE_OPEN,
	MODE_SHUT,
	MODE_SETUP,
};
extern enum mode shell_mode; // what psl-spaced has said last, or has been told since
void mode_ask(enum mode to); // changes to it, at once
void mode_unlocked(void);    // the PIN was right, or is gone: back to the desktop, or on with the first use
bool mode_worn(void);        // the headset is on, or nobody has said that it is not
bool mode_worn_known(void);  // somebody has said it since the session began: there is something that notices it
// For main.c: psl-spaced is connected; what may be done now.
void mode_hello(const struct sm_msg *m);
bool mode_lets_action(const char *name);
bool mode_lets_command(int argc, char **argv);

/*
 * What is typed and clicked with a real keyboard or a mouse reaches no window while one of these wants it so (hold.c, 6.9).
 */

enum hold
{
	HOLD_MODE,  // it is locked, or it is the first use: mode.c
	HOLD_PAD,   // a PIN is typed: typing_own() (typing.h) says it
	HOLD_FIELD, // a text is typed into a dialog, the same. The shortcuts go on working
	HOLD_LESSON, // the lesson about typing, as in a dialog
	HOLDS,
};
void hold_keys(enum hold who, bool on);
bool keys_held(void); // by one of them
// For main.c, whenever something may have changed. panel: one that Esc closes can be seen (10.4); next: one has been asked for
void hold_escape(bool panel, bool next);
bool keys_held_by(enum hold who);

/*
 * Parallel spaces (spaces.c, 3.12, 7, 9.11)
 */

#define MAX_SPACES 10
#define MAX_SPACE_ID 99
#define SPACE_NAME 24 // characters at most
struct space
{
	int id;        // 1 ... MAX_SPACE_ID
	char kind[16]; // "default", "viewing", "meditation", "productivity", "own"
	char name[SPACE_NAME * 4 + 1]; // that the user has given it, or ""
	char environment[16];          // as in struct settings
	double immersion;
	char dock[1024];
	// Not in the file:
	char last[16]; // the scenery that was in use last, for the button that switches it (9.3)
	double before; // the immersion before a scenery was chosen (6.6)
};
extern struct space spaces[MAX_SPACES]; // in the order of the panel
extern int nspaces;
extern int space_now; // the number of the one in view

struct space *space_find(int id); // or NULL
struct space *space_here(void);   // the one in view. NULL in the settings application, which knows nothing about spaces
struct space *space_default(void);
const char *space_name(const struct space *s); // in the language in use
// Changes to it, and a message says its name. Nothing happens when it is in view or does not exist.
void space_go(int id);
struct space *space_add(void); // behind the others (9.11). NULL: there are MAX_SPACES already
void space_rename(struct space *s, const char *name); // a name that cannot be seen changes nothing
void space_delete(struct space *s); // what is in it goes to the default space, which itself stays
void spaces_take(void);           // for settings.c: settings that belong to the space in view may have changed
void spaces_save(void);           // the file is written at once
void spaces_save_later(void);     // in a moment, when nothing changes any more
void spaces_flush(void);          // at once, when there is something to write
void spaces_hello(int told);      // for main.c: psl-spaced is connected; told: the one in view there, 0: it has none yet

/*
 * The lock (lock.c, 6.9, 9.12)
 */

bool lock_has_pin(void); // there is one, or a file that cannot be read
void lock_look(void);    // the file may have come or gone: tells the others, and opens the lock when there is none any more
void lock_now(void);     // or says that there is no PIN
void lock_begin(void);   // for mode.c: it is locked now, the pad comes up
void lock_end(void);     // for mode.c: it is not any more, or the first use begins. No pad stays
void lock_set(const char *from);    // asks for a new PIN, and for the old one before when there is one
void lock_remove(const char *from); // asks for it once more

/*
 * The first use, the calibration of the eyes (setup.c, 6.10, 9.13), and the lessons (lesson.c, 9.14)
 */

void setup_begin(bool from_desktop); // from the first page. from_desktop: it can be cancelled, and changes nothing then
void setup_eyes(void);               // only the calibration, from the desktop
bool setup_going_on(void);           // for mode.c: a page is there, if out of sight while it is locked. It goes on, or it is over
void setup_end(void);                // for mode.c: the mode is another one
void setup_card_end(void);           // for mode.c and lesson.c: the card that offers the calibration is only for the desktop
bool setup_eyes_there(void);         // the eyes have had data in this session: they can be calibrated
bool setup_eyes_point(void);         // for texts: otherwise the head points, or steps in because there are no data
void lessons_begin(void);
bool lessons_on(void);
void lessons_end(void);                  // for mode.c, too: they are about the desktop
void lessons_home(void);                 // for library.c: the home action has made it come up
void lessons_opens(const struct app *a); // for library.c and dock.c: the icon of this application has been clicked
void lessons_key(void);                  // for keyboard.c: one of its keys has been pressed
void lessons_keyboard_gone(void);        // for keyboard.c

/*
 * Small pictures of the sceneries (views.c).
 */

// Begins to compute all of them, one after the other, so many pixels wide and high and with this field of view (radians, from
// the left edge to the right one), if that has not been done. ready is called after each of them.
void views_make(int w, int h, float fov, void (*ready)(void));
// Draws one in a rectangle with round corners. false: it is not ready yet
bool view_draw(cairo_t *cr, int scenery, double x, double y, double w, double h, double r);

/*
 * What the parts offer to each other.
 */

// Panels by name ("library", "control", "tasks", "notes", "spaces"): from as in panel_show().
void shell_open(const char *panel, const char *from);
void shell_close(const char *panel);
void shell_toggle(const char *panel, const char *from);
struct panel *shell_front(void); // the one of them that can be seen, or NULL: there is only one at a time (3.4)
bool shell_busy(void);           // one of them is there or comes, or something modal (3.7): nothing opens by itself now

struct menu_item
{
	char id[32];
	char text[96];
	const char *icon; // in front of the text, or NULL: a tick at the present one of a list (9.7), the bin of a notification (9.5)
	bool head;        // the first line only: small and grey, what the menu is about. It cannot be chosen
	bool faint;       // not available
	bool red;
};
// Opens a menu at a point (dp) of a panel. One menu at a time. chosen gets the id of the item; the menu is closed then.
void menu_open(const char *parent, double x, double y, bool above, const struct menu_item *items, int n,
               void (*chosen)(const char *id, void *data), void *data);
void menu_move(const char *parent, double x, double y, bool above); // to another point, when it is the menu of this panel
void menu_close(void);
// Whether the pinch that begins at this region has just closed the menu that this region had opened. That is all it does (3.6)
bool menu_left_by(const char *panel, const char *region);

// Asks a question. answer gets the number of the button (0: the first), or -1 when the question went away. One
// question at a time; others wait.
void dialog_ask(const char *title, const char *text, const char *const buttons[], int n, int red,
                void (*answer)(int button, void *data), void *data);
// Asks for a line of text of at most limit characters, which begins as value. take: the button that takes it, though not a text
// in which nothing can be seen. typed gets it, or NULL.
void dialog_ask_text(const char *title, const char *value, int limit, const char *take,
                     void (*typed)(const char *text, void *data), void *data);
// The matter has settled itself: takes back the question with this data. Its answer gets -1, or NULL.
void dialog_withdraw(const void *data);
void power_open(void); // the panel to shut down or restart
bool power_crown(const char *action); // while it is locked and during the first use; true when that panel has taken it

void toast(const char *text);              // a line for 3 s; replaces the one before. Not while it is locked
void toast_icon(const char *icon, const char *text);
void toast_sign(const char *icon, uint32_t rgb, const char *text); // the icon has this colour
void toast_always(const char *icon, const char *text); // also while it is locked: what is not about anything in there
extern void (*toast_instead)(const char *text); // somebody else shows them, or NULL
void feedback_volume(void);                // shows the volume for 3 s, or says that there is none
void feedback_immersion(double value);

// For the lessons (6.10): this part of the bar of every window has a blue edge: "move", "close", or NULL, none.
void bars_mark(const char *region);
void bars_keyboard(void); // the keyboard comes: the menu of a bar gives way to it

bool keyboard_on(void);
void keyboard_toggle(void);
void keyboard_behind_panel(void);  // an exclusive panel has come up

int notes_unread(void);
void notes_open(const char *from); // the panel, everything counts as read then
// Something has come up in another space (9.5): a card that is not kept says so and leads there. asks: a dialog of this
// window, which waits for an answer; or else the window itself.
void notes_elsewhere(const struct win *w, bool asks);
// Nothing pops up while one of these wants it so (9.5).
enum quiet
{
	QUIET_LOCKED,  // what has come in meanwhile pops up afterwards
	QUIET_LESSONS,
	QUIET_CARD,    // another card is in its place: it waits
	QUIETS,
};
void notes_quiet(enum quiet who, bool on);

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
void config_path(char *out, size_t size, const char *name);     // of a file with what the user has set; "": there is no home
char *read_file(const char *path, size_t max);                  // malloc, or NULL
bool write_file(const char *path, const char *text);            // through a temporary file and rename
// What takes long does not hold up the loop (work.c): work(data) runs in a thread, then done(data) in the loop. To be called
// from the loop: there the signals that end the program are blocked, and the thread does not take them away from it.
void in_background(void (*work)(void *data), void (*done)(void *data), void *data);
bool background_end(double seconds); // after the loop: waits for what is still being done; false: that takes longer

#endif
