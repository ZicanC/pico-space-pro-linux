// SPDX-License-Identifier: BSL-1.0
/*
 * toplevel.c - one panel as an ordinary window of the compositor: the settings application
 * (psl-shell --settings, 05-shell.md 9.9).
 *
 * The other end of the panel's connection is here instead of in psl-spaced: over a pair of sockets
 * this file answers panel.c with the same messages (05-shell.md 8), shows the canvas in an
 * xdg_toplevel, and makes presses out of what the mouse pointer does. A window is not told what the
 * user looks at, so nothing lights up before it is clicked.
 */
#define _GNU_SOURCE
#include "shell.h"
#include "ui_private.h"

#include "../shell-proto/shell_proto.h"
#include "xdg-shell-client-protocol.h"

#include <errno.h>
#include <linux/input-event-codes.h>
#include <math.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <unistd.h>
#include <wayland-client.h>
#include <wayland-cursor.h>

#define BUFFERS 3
#define MOVED 12.0  // so far (dp) a press may wander and is still a click, as in the contents of a window (4.4)
#define LONG 0.5    // held for so long it is no click any more
#define WHEEL 3.0   // dp for one unit of scrolling. psl-spaced sends 0.33 for each dp, so the page stays under the hand (4.5)

struct buffer
{
	struct wl_buffer *wl;
	uint8_t *map;
	size_t size;
	int w, h; // pixels
	bool busy;
};

static struct
{
	struct panel *p;
	double min_w, min_h;
	struct wl_display *display;
	struct wl_compositor *compositor;
	struct wl_shm *shm;
	struct wl_seat *seat;
	struct wl_pointer *pointer;
	struct wl_keyboard *keyboard;
	struct xdg_wm_base *wm;
	struct wl_surface *surface;
	struct xdg_surface *xdg;
	struct xdg_toplevel *top;
	struct wl_cursor_theme *cursors;
	struct wl_surface *cursor;
	struct buffer buffers[BUFFERS];
	bool configured;
	int scale, asked_scale; // pixels per dp: in use, what the compositor prefers

	int sock; // our end of the pair
	uint8_t *canvas; // of the panel
	size_t canvas_size;
	int cw, ch, cscale;
	bool drawn, dirty; // there is something on it; it has changed since it was shown last
	int committed;     // the panel waits for "done" with this number
	struct wl_callback *frame; // the compositor will say when it wants the next picture
	struct region reg[MAX_REGIONS];
	int nreg;

	double x, y; // the pointer
	struct
	{
		bool on, drag;
		char region[32], scroll[32]; // what is pressed; what scrolls when it is dragged
		bool slider;
		double x0, y0, t0;
	} press;
	struct // scrolling: one gesture for as long as it does not pause
	{
		double dx, dy; // since the last frame of the pointer
		double sx, sy; // since the gesture began
		enum { NOT_YET, PAGE, SLIDER } what;
		char slider[32];
		double x;  // where the finger would be on the slider
		int timer; // ends it
	} wheel;
} top = {.sock = -1, .scale = 1, .asked_scale = 1};

/*
 * What the panel is told.
 */

static struct sm_out out;

static struct sm_out *
say(const char *verb)
{
	sm_begin(&out, verb);
	return &out;
}

static void
said(void)
{
	if (sm_send(top.sock, &out, -1) != 0 && errno != EAGAIN) {
		perror("psl-shell: settings");
	}
}

static void
say_press(const char *verb, const char *region, double x, double y)
{
	struct sm_out *m = say(verb);
	sm_str(m, "id", top.p->id);
	sm_str(m, "region", region);
	sm_num(m, "x", x);
	sm_num(m, "y", y);
	sm_str(m, "by", "program");
}

static void
say_drag(const char *region, const char *phase, double x, double y, double dx, double dy)
{
	say_press("drag", region, x, y);
	sm_str(&out, "phase", phase);
	sm_num(&out, "dx", dx);
	sm_num(&out, "dy", dy);
	said();
}

static void
say_hello(void)
{
	struct sm_out *m = say("hello");
	sm_int(m, "version", SM_VERSION);
	sm_int(m, "scale", top.scale);
	said();
}

/*
 * The pointer.
 */

static const struct region *
region_at(double x, double y, bool scroll)
{
	for (int i = top.nreg - 1; i >= 0; i--) {
		const struct region *r = &top.reg[i];
		if (x >= r->x && y >= r->y && x < r->x + r->w && y < r->y + r->h && (r->kind == UI_SCROLL) == scroll &&
		    (scroll || r->kind != UI_AREA)) {
			return r;
		}
	}
	return NULL;
}

static void
press_begin(void)
{
	const struct region *r = region_at(top.x, top.y, false), *s = region_at(top.x, top.y, true);
	memset(&top.press, 0, sizeof(top.press));
	top.press.on = true;
	top.press.x0 = top.x;
	top.press.y0 = top.y;
	top.press.t0 = ui_now();
	if (r) {
		copy_str(top.press.region, sizeof(top.press.region), r->name);
		top.press.slider = r->kind == UI_SLIDER;
	}
	if (s && !top.press.slider) {
		copy_str(top.press.scroll, sizeof(top.press.scroll), s->name);
	}
	if (r) {
		say_press("down", top.press.region, top.x, top.y);
		said();
	}
}

static const char *
dragged(void)
{
	return top.press.slider ? top.press.region : top.press.scroll;
}

static void
press_move(void)
{
	if (!top.press.on) {
		return;
	}
	double dx = top.x - top.press.x0, dy = top.y - top.press.y0;
	if (!top.press.drag && hypot(dx, dy) < MOVED) {
		return;
	}
	bool first = !top.press.drag;
	top.press.drag = true;
	if (dragged()[0]) {
		say_drag(dragged(), first ? "begin" : "move", top.x, top.y, dx, dy);
	}
}

static void
press_end(bool lost)
{
	if (!top.press.on) {
		return;
	}
	top.press.on = false;
	if (top.press.drag && dragged()[0]) {
		say_drag(dragged(), lost ? "cancel" : "end", top.x, top.y, top.x - top.press.x0, top.y - top.press.y0);
	}
	if (!top.press.region[0]) {
		return;
	}
	bool held = ui_now() - top.press.t0 > LONG;
	say_press(top.press.drag || lost || held ? "up" : "click", top.press.region, top.press.x0, top.press.y0);
	if (held && !top.press.drag && !lost) {
		sm_int(&out, "long", 1);
	}
	said();
}

// Turning the wheel is a short drag of what scrolls below the pointer. d > 0: further down.
static void
scroll_by(double d)
{
	const struct region *s = region_at(top.x, top.y, true);
	if (s && !top.press.on && fabs(d) > 0) {
		say_drag(s->name, "begin", top.x, top.y, 0, 0);
		say_drag(s->name, "move", top.x, top.y, 0, -d);
		say_drag(s->name, "end", top.x, top.y, 0, -d);
	}
}

/*
 * Pinching and pulling in a window arrives here as scrolling: a slider has to follow it, too. What the gesture is for is
 * decided once, by where it begins to go.
 */

static void
wheel_end(void *data)
{
	(void)data;
	if (top.wheel.what == SLIDER) {
		say_drag(top.wheel.slider, "end", top.wheel.x, top.y, top.wheel.x - top.x, 0);
	}
	memset(&top.wheel, 0, sizeof(top.wheel));
}

static void
wheel_turn(void)
{
	double dx = top.wheel.dx, dy = top.wheel.dy;
	top.wheel.dx = top.wheel.dy = 0;
	if ((dx == 0 && dy == 0) || top.press.on) {
		return;
	}
	ui_timer_stop(&top.wheel.timer);
	top.wheel.timer = ui_timer(0.3, wheel_end, NULL);
	top.wheel.sx += dx;
	top.wheel.sy += dy;
	if (top.wheel.what == NOT_YET) {
		const struct region *r = region_at(top.x, top.y, false);
		if (!r || r->kind != UI_SLIDER || fabs(top.wheel.sy) > MOVED) {
			top.wheel.what = PAGE;
			dy = top.wheel.sy;
		} else if (fabs(top.wheel.sx) > MOVED) {
			top.wheel.what = SLIDER;
			copy_str(top.wheel.slider, sizeof(top.wheel.slider), r->name);
			top.wheel.x = top.x;
			dx = top.wheel.sx;
			say_drag(top.wheel.slider, "begin", top.x, top.y, 0, 0);
		}
	}
	if (top.wheel.what == PAGE) {
		scroll_by(dy);
	} else if (top.wheel.what == SLIDER) {
		top.wheel.x -= dx; // what is scrolled to the right has been pulled to the left
		say_drag(top.wheel.slider, "move", top.wheel.x, top.y, top.wheel.x - top.x, 0);
	}
}

static void
on_enter(void *data, struct wl_pointer *p, uint32_t serial, struct wl_surface *s, wl_fixed_t x, wl_fixed_t y)
{
	(void)data;
	(void)s;
	top.x = wl_fixed_to_double(x);
	top.y = wl_fixed_to_double(y);
	if (!top.cursors) {
		const char *size = getenv("XCURSOR_SIZE");
		top.cursors = wl_cursor_theme_load(getenv("XCURSOR_THEME"), (size && atoi(size) > 0 ? atoi(size) : 24) * top.scale, top.shm);
	}
	struct wl_cursor *c = top.cursors ? wl_cursor_theme_get_cursor(top.cursors, "default") : NULL;
	c = c || !top.cursors ? c : wl_cursor_theme_get_cursor(top.cursors, "left_ptr");
	if (!c) {
		return; // the compositor keeps the one it has
	}
	struct wl_cursor_image *i = c->images[0];
	wl_pointer_set_cursor(p, serial, top.cursor, (int)i->hotspot_x / top.scale, (int)i->hotspot_y / top.scale);
	wl_surface_set_buffer_scale(top.cursor, top.scale);
	wl_surface_attach(top.cursor, wl_cursor_image_get_buffer(i), 0, 0);
	wl_surface_damage_buffer(top.cursor, 0, 0, INT32_MAX, INT32_MAX);
	wl_surface_commit(top.cursor);
}

static void
on_leave(void *data, struct wl_pointer *p, uint32_t serial, struct wl_surface *s)
{
	(void)data;
	(void)p;
	(void)serial;
	(void)s;
	press_end(true);
}

static void
on_motion(void *data, struct wl_pointer *p, uint32_t time, wl_fixed_t x, wl_fixed_t y)
{
	(void)data;
	(void)p;
	(void)time;
	top.x = wl_fixed_to_double(x);
	top.y = wl_fixed_to_double(y);
	press_move();
}

static void
on_button(void *data, struct wl_pointer *p, uint32_t serial, uint32_t time, uint32_t button, uint32_t state)
{
	(void)data;
	(void)p;
	(void)serial;
	(void)time;
	if (button != BTN_LEFT) {
		return;
	}
	if (state == WL_POINTER_BUTTON_STATE_PRESSED) {
		press_end(true);
		press_begin();
	} else {
		press_end(false);
	}
}

static void
on_axis(void *data, struct wl_pointer *p, uint32_t time, uint32_t axis, wl_fixed_t value)
{
	(void)data;
	(void)p;
	(void)time;
	double *d = axis == WL_POINTER_AXIS_VERTICAL_SCROLL ? &top.wheel.dy : &top.wheel.dx;
	*d += wl_fixed_to_double(value) * WHEEL;
}

static void
on_frame(void *data, struct wl_pointer *p)
{
	(void)data;
	(void)p;
	wheel_turn();
}

static void
on_axis_source(void *data, struct wl_pointer *p, uint32_t source)
{
	(void)data;
	(void)p;
	(void)source;
}

static void
on_axis_stop(void *data, struct wl_pointer *p, uint32_t time, uint32_t axis)
{
	(void)data;
	(void)p;
	(void)time;
	(void)axis;
}

static void
on_axis_discrete(void *data, struct wl_pointer *p, uint32_t axis, int32_t steps)
{
	(void)data;
	(void)p;
	(void)axis;
	(void)steps;
}

static const struct wl_pointer_listener pointer_listener = {
    .enter = on_enter,
    .leave = on_leave,
    .motion = on_motion,
    .button = on_button,
    .axis = on_axis,
    .frame = on_frame,
    .axis_source = on_axis_source,
    .axis_stop = on_axis_stop,
    .axis_discrete = on_axis_discrete,
};

/*
 * The keyboard: only what scrolls. The keys are taken by their place, no layout is needed for them.
 */

static void
on_keymap(void *data, struct wl_keyboard *k, uint32_t format, int32_t fd, uint32_t size)
{
	(void)data;
	(void)k;
	(void)format;
	(void)size;
	close(fd);
}

static void
on_kb_enter(void *data, struct wl_keyboard *k, uint32_t serial, struct wl_surface *s, struct wl_array *keys)
{
	(void)data;
	(void)k;
	(void)serial;
	(void)s;
	(void)keys;
}

static void
on_kb_leave(void *data, struct wl_keyboard *k, uint32_t serial, struct wl_surface *s)
{
	(void)data;
	(void)k;
	(void)serial;
	(void)s;
}

static void
on_key(void *data, struct wl_keyboard *k, uint32_t serial, uint32_t time, uint32_t key, uint32_t state)
{
	(void)data;
	(void)k;
	(void)serial;
	(void)time;
	if (state != WL_KEYBOARD_KEY_STATE_PRESSED) {
		return;
	}
	double page = top.p->h * 0.8, d = 0;
	switch (key) {
	case KEY_UP: d = -88; break;
	case KEY_DOWN: d = 88; break;
	case KEY_PAGEUP: d = -page; break;
	case KEY_PAGEDOWN: d = page; break;
	case KEY_HOME: d = -1e6; break;
	case KEY_END: d = 1e6; break;
	default: return;
	}
	for (int i = 0; i < top.nreg && !top.press.on; i++) {
		const struct region *r = &top.reg[i];
		if (r->kind == UI_SCROLL) {
			double x = top.x, y = top.y;
			top.x = r->x + r->w / 2;
			top.y = r->y + r->h / 2;
			scroll_by(d);
			top.x = x;
			top.y = y;
			return;
		}
	}
}

static void
on_modifiers(void *data, struct wl_keyboard *k, uint32_t serial, uint32_t down, uint32_t latched, uint32_t locked, uint32_t group)
{
	(void)data;
	(void)k;
	(void)serial;
	(void)down;
	(void)latched;
	(void)locked;
	(void)group;
}

static void
on_repeat(void *data, struct wl_keyboard *k, int32_t rate, int32_t delay)
{
	(void)data;
	(void)k;
	(void)rate;
	(void)delay;
}

static const struct wl_keyboard_listener keyboard_listener = {
    .keymap = on_keymap,
    .enter = on_kb_enter,
    .leave = on_kb_leave,
    .key = on_key,
    .modifiers = on_modifiers,
    .repeat_info = on_repeat,
};

static void
on_capabilities(void *data, struct wl_seat *seat, uint32_t caps)
{
	(void)data;
	if ((caps & WL_SEAT_CAPABILITY_POINTER) && !top.pointer) {
		top.pointer = wl_seat_get_pointer(seat);
		wl_pointer_add_listener(top.pointer, &pointer_listener, NULL);
	} else if (!(caps & WL_SEAT_CAPABILITY_POINTER) && top.pointer) {
		press_end(true);
		wl_pointer_release(top.pointer);
		top.pointer = NULL;
	}
	if ((caps & WL_SEAT_CAPABILITY_KEYBOARD) && !top.keyboard) {
		top.keyboard = wl_seat_get_keyboard(seat);
		wl_keyboard_add_listener(top.keyboard, &keyboard_listener, NULL);
	} else if (!(caps & WL_SEAT_CAPABILITY_KEYBOARD) && top.keyboard) {
		wl_keyboard_release(top.keyboard);
		top.keyboard = NULL;
	}
}

static void
on_seat_name(void *data, struct wl_seat *seat, const char *name)
{
	(void)data;
	(void)seat;
	(void)name;
}

static const struct wl_seat_listener seat_listener = {.capabilities = on_capabilities, .name = on_seat_name};

/*
 * The picture. The canvas is copied: a compositor may keep a buffer until it gets the next one.
 */

static void
on_release(void *data, struct wl_buffer *wl)
{
	(void)wl;
	((struct buffer *)data)->busy = false;
}

static const struct wl_buffer_listener buffer_listener = {.release = on_release};

static struct buffer *
buffer_get(int w, int h)
{
	struct buffer *b = NULL;
	for (int i = 0; i < BUFFERS && !b; i++) {
		b = top.buffers[i].busy ? NULL : &top.buffers[i];
	}
	if (!b || (b->wl && b->w == w && b->h == h)) {
		return b;
	}
	if (b->wl) {
		wl_buffer_destroy(b->wl);
		munmap(b->map, b->size);
	}
	*b = (struct buffer){.w = w, .h = h, .size = (size_t)w * (size_t)h * 4};
	int fd = memfd_create("psl-settings", MFD_CLOEXEC);
	if (fd < 0 || ftruncate(fd, (off_t)b->size) != 0 ||
	    (b->map = mmap(NULL, b->size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0)) == MAP_FAILED) {
		perror("psl-shell: settings");
		exit(1);
	}
	struct wl_shm_pool *pool = wl_shm_create_pool(top.shm, fd, (int32_t)b->size);
	b->wl = wl_shm_pool_create_buffer(pool, 0, w, h, w * 4, WL_SHM_FORMAT_ARGB8888);
	wl_buffer_add_listener(b->wl, &buffer_listener, b);
	wl_shm_pool_destroy(pool);
	close(fd);
	return b;
}

static void
say_done(void)
{
	struct sm_out *m = say("done");
	sm_str(m, "id", top.p->id);
	sm_int(m, "n", top.committed);
	top.committed = 0;
	said();
}

static void
on_frame_wanted(void *data, struct wl_callback *c, uint32_t time)
{
	(void)data;
	(void)time;
	wl_callback_destroy(c);
	top.frame = NULL;
	if (top.committed) {
		say_done();
	}
}

static const struct wl_callback_listener frame_listener = {.done = on_frame_wanted};

static void
present(void)
{
	if (!top.dirty || !top.configured) {
		return;
	}
	struct buffer *b = buffer_get(top.cw, top.ch);
	if (!b) {
		return; // on_release() comes with the next events, and then this again
	}
	memcpy(b->map, top.canvas, b->size);
	wl_surface_set_buffer_scale(top.surface, top.cscale);
	wl_surface_attach(top.surface, b->wl, 0, 0);
	wl_surface_damage_buffer(top.surface, 0, 0, b->w, b->h);
	if (!top.frame) {
		top.frame = wl_surface_frame(top.surface);
		wl_callback_add_listener(top.frame, &frame_listener, NULL);
	}
	wl_surface_commit(top.surface);
	b->busy = true;
	top.dirty = false;
}

/*
 * What the panel says.
 */

static void
take_canvas(const struct sm_msg *m, int fd)
{
	int s = sm_int_or(m, "scale", 1), w = (int)lround(sm_num_or(m, "w", 1) * s), h = (int)lround(sm_num_or(m, "h", 1) * s);
	size_t size = (size_t)w * (size_t)h * 4;
	void *map = mmap(NULL, size, PROT_READ, MAP_SHARED, fd, 0);
	if (map == MAP_FAILED) {
		perror("psl-shell: settings");
		return;
	}
	if (top.canvas) {
		munmap(top.canvas, top.canvas_size);
	}
	top.canvas = map;
	top.canvas_size = size;
	top.cw = w;
	top.ch = h;
	top.cscale = s;
	top.drawn = top.dirty = false;
	top.committed = 0;
}

// NAME:KIND:X,Y,W,H, and there may be a colon in the name.
static void
take_regions(const struct sm_msg *m)
{
	static const char *const kinds[] = {"button", "move", "slider", "scroll", "area"};
	top.nreg = 0;
	for (int i = 0; i < m->n && top.nreg < MAX_REGIONS; i++) {
		const char *text = m->pair[i].value, *box = strrchr(text, ':'), *kind = box;
		while (kind && kind > text && kind[-1] != ':') {
			kind--;
		}
		struct region r = {0};
		if (strcmp(m->pair[i].key, "r") != 0 || !box || kind <= text || (size_t)(kind - text) > sizeof(r.name) ||
		    sscanf(box, ":%lf,%lf,%lf,%lf", &r.x, &r.y, &r.w, &r.h) != 4) {
			continue;
		}
		memcpy(r.name, text, (size_t)(kind - text) - 1);
		for (int k = 0; k < 5; k++) {
			size_t n = strlen(kinds[k]);
			r.kind = (size_t)(box - kind) == n && !strncmp(kind, kinds[k], n) ? (enum ui_kind)k : r.kind;
		}
		top.reg[top.nreg++] = r;
	}
}

static void
on_panel(int fd, short revents, void *data)
{
	(void)revents;
	(void)data;
	static struct sm_msg m;
	int got;
	for (int rc; (rc = sm_recv(fd, &m, &got)) != 0;) {
		if (rc == -1) {
			ui_quit(1);
			return;
		}
		if (rc != 1) {
			continue;
		}
		const char *id = sm_get_or(&m, "id", "");
		bool ours = !strcmp(id, top.p->id);
		if (!strcmp(m.verb, "hello")) {
			say_hello();
		} else if (!strcmp(m.verb, "panel") && ours && got >= 0) {
			take_canvas(&m, got);
		} else if (!strcmp(m.verb, "regions") && ours) {
			take_regions(&m);
		} else if (!strcmp(m.verb, "commit") && ours) {
			top.drawn = top.dirty = true;
			top.committed = sm_int_or(&m, "n", 0);
			present();
			if (!top.frame) { // it cannot be shown yet: nobody will ask for the next one
				say_done();
			}
		} else if (!strcmp(m.verb, "show") && ours) {
			struct sm_out *o = say("shown");
			sm_str(o, "id", id);
			sm_int(o, "on", 1);
			sm_str(o, "why", "asked");
			said();
		}
		if (got >= 0) {
			close(got);
		}
	}
	wl_display_flush(top.display);
}

/*
 * The window.
 */

static void
on_ping(void *data, struct xdg_wm_base *wm, uint32_t serial)
{
	(void)data;
	xdg_wm_base_pong(wm, serial);
}

static const struct xdg_wm_base_listener wm_listener = {.ping = on_ping};

static void
on_xdg_configure(void *data, struct xdg_surface *xdg, uint32_t serial)
{
	(void)data;
	xdg_surface_ack_configure(xdg, serial);
	top.configured = true;
	if (top.asked_scale != top.scale) {
		top.scale = top.asked_scale;
		say_hello(); // the panel makes new canvases
	}
	top.dirty = top.drawn;
	present();
}

static const struct xdg_surface_listener xdg_listener = {.configure = on_xdg_configure};

static void
on_top_configure(void *data, struct xdg_toplevel *t, int32_t w, int32_t h, struct wl_array *states)
{
	(void)data;
	(void)t;
	(void)states;
	if (w > 0 && h > 0) {
		panel_size(top.p, fmax(w, top.min_w), fmax(h, top.min_h));
	}
}

static void
on_top_close(void *data, struct xdg_toplevel *t)
{
	(void)data;
	(void)t;
	ui_quit(0);
}

static void
on_top_bounds(void *data, struct xdg_toplevel *t, int32_t w, int32_t h)
{
	(void)data;
	(void)t;
	(void)w;
	(void)h;
}

static void
on_top_capabilities(void *data, struct xdg_toplevel *t, struct wl_array *c)
{
	(void)data;
	(void)t;
	(void)c;
}

static const struct xdg_toplevel_listener top_listener = {
    .configure = on_top_configure,
    .close = on_top_close,
    .configure_bounds = on_top_bounds,
    .wm_capabilities = on_top_capabilities,
};

static void
on_surface_output(void *data, struct wl_surface *s, struct wl_output *o)
{
	(void)data;
	(void)s;
	(void)o;
}

static void
on_surface_scale(void *data, struct wl_surface *s, int32_t factor)
{
	(void)data;
	(void)s;
	top.asked_scale = factor < 1 ? 1 : factor > MAX_SCALE ? MAX_SCALE : factor;
	if (top.configured && top.asked_scale != top.scale) {
		top.scale = top.asked_scale;
		say_hello();
	}
}

static void
on_surface_transform(void *data, struct wl_surface *s, uint32_t transform)
{
	(void)data;
	(void)s;
	(void)transform;
}

static const struct wl_surface_listener surface_listener = {
    .enter = on_surface_output,
    .leave = on_surface_output,
    .preferred_buffer_scale = on_surface_scale,
    .preferred_buffer_transform = on_surface_transform,
};

static uint32_t
least(uint32_t a, uint32_t b)
{
	return a < b ? a : b;
}

static void
on_global(void *data, struct wl_registry *r, uint32_t name, const char *interface, uint32_t version)
{
	(void)data;
	if (!strcmp(interface, wl_compositor_interface.name)) {
		top.compositor = wl_registry_bind(r, name, &wl_compositor_interface, least(version, 6));
	} else if (!strcmp(interface, wl_shm_interface.name)) {
		top.shm = wl_registry_bind(r, name, &wl_shm_interface, 1);
	} else if (!strcmp(interface, wl_seat_interface.name) && !top.seat) {
		top.seat = wl_registry_bind(r, name, &wl_seat_interface, least(version, 5));
		wl_seat_add_listener(top.seat, &seat_listener, NULL);
	} else if (!strcmp(interface, xdg_wm_base_interface.name)) {
		top.wm = wl_registry_bind(r, name, &xdg_wm_base_interface, least(version, 5));
		xdg_wm_base_add_listener(top.wm, &wm_listener, NULL);
	}
}

static void
on_global_remove(void *data, struct wl_registry *r, uint32_t name)
{
	(void)data;
	(void)r;
	(void)name;
}

static const struct wl_registry_listener registry_listener = {.global = on_global, .global_remove = on_global_remove};

static void
on_wayland(int fd, short revents, void *data)
{
	(void)fd;
	(void)revents;
	(void)data;
	if (wl_display_dispatch(top.display) < 0) {
		fprintf(stderr, "psl-shell: the connection to the compositor has ended\n");
		ui_quit(1);
		return;
	}
	present(); // a buffer may have become free
	wl_display_flush(top.display);
}

bool
toplevel_open(struct panel *p, const char *app_id, const char *title, double min_w, double min_h)
{
	top.p = p;
	top.min_w = min_w;
	top.min_h = min_h;
	top.display = wl_display_connect(NULL);
	if (!top.display) {
		fprintf(stderr, "psl-shell: there is no compositor to open a window on\n");
		return false;
	}
	wl_registry_add_listener(wl_display_get_registry(top.display), &registry_listener, NULL);
	wl_display_roundtrip(top.display);
	int pair[2];
	if (!top.compositor || !top.shm || !top.wm || socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC | SOCK_NONBLOCK, 0, pair) != 0) {
		fprintf(stderr, "psl-shell: the compositor cannot show an ordinary window\n");
		return false;
	}
	top.sock = pair[0];
	ui_watch(top.sock, POLLIN, on_panel, NULL);
	ui_connect_fd(pair[1]);

	top.cursor = wl_compositor_create_surface(top.compositor);
	top.surface = wl_compositor_create_surface(top.compositor);
	wl_surface_add_listener(top.surface, &surface_listener, NULL);
	top.xdg = xdg_wm_base_get_xdg_surface(top.wm, top.surface);
	xdg_surface_add_listener(top.xdg, &xdg_listener, NULL);
	top.top = xdg_surface_get_toplevel(top.xdg);
	xdg_toplevel_add_listener(top.top, &top_listener, NULL);
	xdg_toplevel_set_app_id(top.top, app_id);
	xdg_toplevel_set_title(top.top, title);
	xdg_toplevel_set_min_size(top.top, (int32_t)min_w, (int32_t)min_h);
	wl_surface_commit(top.surface);
	ui_watch(wl_display_get_fd(top.display), POLLIN, on_wayland, NULL);
	wl_display_flush(top.display);
	return true;
}

void
toplevel_title(const char *title)
{
	if (top.top) {
		xdg_toplevel_set_title(top.top, title);
		wl_display_flush(top.display);
	}
}
