// SPDX-License-Identifier: BSL-1.0
// What ui.c, panel.c and draw.c share. The parts of the shell use ui.h only.
#ifndef PSL_UI_PRIVATE_H
#define PSL_UI_PRIVATE_H

#include "ui.h"

#define MAX_PANELS 64
#define MAX_REGIONS 72
#define MAX_SCALE 4 // pixels per dp that psl-spaced takes (8.2)
#define MAX_TIP 100 // bytes: the name of a space can have 24 characters of 4

struct region
{
	char name[32];
	enum ui_kind kind;
	double x, y, w, h;
	char tip[MAX_TIP];
	bool tip_above;
};

struct panel_priv
{
	int scale, pw, ph; // pixels per dp, size of the canvas
	int fd;            // memfd, -1: plain memory (offline)
	uint8_t *map;
	size_t size;
	cairo_surface_t *surface;

	struct region reg[MAX_REGIONS], sent[MAX_REGIONS];
	int nreg, nsent; // nsent -1: nothing sent yet
	bool drawing;

	bool damaged;
	double x0, y0, x1, y1; // dp

	bool announced;  // psl-spaced knows this canvas
	bool busy;       // a commit has not been answered
	int serial;      // of the last commit
	bool drawn;      // there has been a commit since it was announced
	bool wanted, show_pending;
	unsigned since;    // which of all the panels was asked for before which
	bool shown_before; // it was wanted already when that was asked for, and psl-spaced knows it
	bool hide_sent;    // and no show since
	bool away;         // out of sight for a while, it comes back by itself
	char from[32];
	bool attached;
	char parent[32];
	double ax, ay, lift;
	bool above;
	bool spent;  // the press that goes on does nothing any more
	bool closed; // it has closed the menu that was opened there: it clicks nothing, but it can still pull a list

	bool dropping;
	void (*then)(struct panel *p);
};

// ui.c
void link_send_fd(struct sm_out *m, int fd);

// panel.c
void panels_connected(int scale);
void panels_disconnected(void);
bool panels_message(const struct sm_msg *m); // true: it was about a panel
void panels_draw(void);
void panels_redraw_all(void);

// draw.c
void draw_init(const char *data_dir);
void draw_scale(int scale); // text is measured as it is drawn with so many pixels per dp
extern int draw_cuts; // texts that ended with an ellipsis since it was set to 0 (offline)

#endif
