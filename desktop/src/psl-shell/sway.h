// SPDX-License-Identifier: BSL-1.0
// sway - what apps.c, wins.c, floats.c, sway.c, library.c and dock.c tell each other. What the other parts need is in shell.h.
#ifndef PSL_SHELL_SWAY_H
#define PSL_SHELL_SWAY_H

#include "shell.h"

#include <sys/types.h>

/*
 * sway.c: what sway has. The lists are made anew after every window that comes, goes or moves.
 */

#define MAX_CONS 128
struct sway_con // a window of an application
{
	long id; // sway's number for it, for [con_id=...]
	pid_t pid;
	bool dialog;   // floating: it belongs to another window, or has a fixed size
	bool full;     // it fills the screen
	double w, h;   // in pixels
	double at[2];  // its corner, among all the displays
	double own[2]; // the size its program has asked for when it came up
	char desk[32]; // the window id, when it is in a workspace desk-<window id>, otherwise ""
	char app_id[64];
	char title[128];
};
#define MAX_DESKS 64
struct sway_desk // a workspace desk-<id>
{
	char id[32];
	int cons;   // windows in it
	long focus; // the one that had the keyboard last, 0: none
	bool lost;  // its display is gone: sway has put it on a screen that has a workspace of its own
	long corner[2]; // of its display, among all the displays
	long size[2];   // of its display
};
extern struct sway_con sway_cons[MAX_CONS];
extern int sway_ncons;
extern struct sway_desk sway_desks[MAX_DESKS];
extern int sway_ndesks;
extern char sway_focus[32]; // the desk that has the keyboard, or ""
extern char sway_rest[64];  // the first workspace in view that is not a desk, or "": there the keyboard is with no window
extern long sway_rest_corner[2];
extern char sway_mode[32];  // the binding mode, "": not known

bool sway_on(void); // there is a connection and the lists are filled
void sway_refresh(void); // has the lists made anew: wins_tree() follows
void sway_hear(void);    // what it has told until now: for typing.c, which hears on its own connection what follows from it
bool sway_has_output(const char *name);
struct sway_desk *sway_desk_find(const char *id); // or NULL
struct sway_con *sway_con_find(long id);           // or NULL
bool sway_not_alone(void); // beside the window with the keyboard there is another one in its workspace: it is or has a dialog

/*
 * wins.c
 */

#define MOST_W 2700 // the largest window (3.3)
#define MOST_H 1800

void wins_tree(void);   // for sway.c: the lists are new
void wins_titles(void); // for sway.c: titles have changed
bool wins_room(void);   // there may be one more window
// A window id made from the id of an application that nothing uses yet. It belongs to this application from now on.
void wins_new_id(const char *app, char out[32]);
void wins_forget_id(const char *id); // it has come to nothing
bool win_there(const struct win *w);  // there is something of the application in it, or there will be in a moment
void wins_rest(void);  // for hold.c: no window has the keyboard, at once
void wins_wake(void);  // the one gets it again that has the focus at psl-spaced

/*
 * floats.c: the dialogs of the applications
 */

void floats_tree(void);  // for wins.c: the lists are new, and every dialog is known to be where it belongs
void floats_focus(void); // for sway.c: sway_focus may have changed
void floats_again(bool other); // for sway.c: sway has forgotten what it was told, other: it is another one
void floats_wish(const struct sway_con *c, double size[2]); // how big its program wants this dialog to be

/*
 * hold.c, for sway.c
 */

void hold_again(void);   // sway is there, or it has forgotten everything: it is told once more
void hold_binding(void); // sway_mode has changed
void hold_focus(void);   // sway_focus may have changed, or the lists are new

/*
 * apps.c
 */

struct app *app_of_app_id(const char *app_id); // whose windows say this app_id, or NULL
bool app_opening(const char *win);             // NULL: any. psl-desktopctl open is at work, the window is not there
const char *app_awaits(const char *app);       // the window it is waiting for, or NULL
void app_opened(const char *win);              // for wins.c: it has come up, or will not
void app_sized(struct app *a, int w, int h);   // for wins.c: the user has given a window of it this size
void copy_line(char *dst, size_t size, const char *src); // text from outside: valid UTF-8 and one line afterwards

/*
 * library.c, for the dock as well
 */

// The icon of an application: with a ring while it is pointed at, dimmed with three dots when it takes long to start.
void app_draw(cairo_t *cr, const struct app *a, double cx, double cy, double d, bool hot, bool down);
#define OPENING_STEP 0.5 // s, the dots change
// A button for an application: its region is prefix and id. A long id is cut, but two never get the same name.
void app_region(char out[32], const char *prefix, const char *id);
struct app *app_of_region(const char *region, const char *prefix); // or NULL

#endif
