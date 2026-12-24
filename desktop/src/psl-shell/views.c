// SPDX-License-Identifier: BSL-1.0
/*
 * views.c - small pictures of the sceneries (05-shell.md 6.6), for the capsules of the spaces (9.11) and for the settings
 * application (9.9). They are computed one after the other in the background, when somebody is going to show them.
 */
#define _GNU_SOURCE
#include "../psl-spaced/environment.h"
#include "shell.h"

#define MAX_VIEWS 8

static cairo_surface_t *views[MAX_VIEWS];
static int nviews; // so many of them are ready
static int view_w, view_h;
static float view_fov;
static void (*tell)(void);

static void
compute(void *px)
{
	env_look(nviews, 0, 0.04f, view_fov, px, view_w, view_h); // straight ahead, a little upwards
}

static void next(void);

static void
done(void *px)
{
	(void)px;
	cairo_surface_mark_dirty(views[nviews++]);
	tell();
	next();
}

static void
next(void)
{
	if (nviews == env_count() || nviews == MAX_VIEWS) {
		return;
	}
	views[nviews] = cairo_image_surface_create(CAIRO_FORMAT_RGB24, view_w, view_h);
	void *px = cairo_image_surface_get_data(views[nviews]);
	if (!px) {
		cairo_surface_destroy(views[nviews]); // no memory: the others would not get any either
	} else if (ui_offline) {
		compute(px);
		done(px);
	} else {
		in_background(compute, done, px);
	}
}

void
views_make(int w, int h, float fov, void (*ready)(void))
{
	if (w == view_w && h == view_h) {
		return;
	}
	while (nviews > 0) { // --shots: the panel and the settings application are drawn by the same program
		cairo_surface_destroy(views[--nviews]);
	}
	view_w = w;
	view_h = h;
	view_fov = fov;
	tell = ready;
	next();
}

bool
view_draw(cairo_t *cr, int scenery, double x, double y, double w, double h, double r)
{
	if (scenery < 0 || scenery >= nviews) {
		return false;
	}
	cairo_save(cr);
	ui_round(cr, x, y, w, h, r);
	cairo_clip(cr);
	cairo_translate(cr, x, y);
	cairo_scale(cr, w / view_w, h / view_h);
	cairo_set_source_surface(cr, views[scenery], 0, 0);
	cairo_pattern_set_extend(cairo_get_source(cr), CAIRO_EXTEND_PAD);
	cairo_paint(cr);
	cairo_restore(cr);
	return true;
}
