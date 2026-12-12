// SPDX-License-Identifier: BSL-1.0
/*
 * psl-wl-fill - minimal Wayland test client (wl_shm + xdg-shell).
 *
 * Shows one toplevel filled with a known pattern, so that a screenshot of the compositor's
 * output can be checked pixel by pixel:
 *
 *   +-----------+-----------+     the four quadrants get the four colours given with
 *   |    c0     |    c1     |     --colors c0,c1,c2,c3 (RRGGBB). With one colour the whole
 *   +-----------+-----------+     surface has that colour.
 *   |    c2     |    c3     |
 *   +-----------+-----------+
 *
 * Usage: psl-wl-fill [--app-id ID] [--title T] [--colors RRGGBB[,RRGGBB,RRGGBB,RRGGBB]]
 *                    [--size WxH] [--fullscreen] [--seconds N]
 * It prints "psl-wl-fill: configured WxH" and, once the compositor has presented the first
 * frame (wl_surface.frame callback), "psl-wl-fill: presented WxH". Runs until SIGTERM/SIGINT
 * or for --seconds.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#include <poll.h>

#include <wayland-client.h>
#include "xdg-shell-client-protocol.h"

struct app
{
	struct wl_display *display;
	struct wl_compositor *compositor;
	struct wl_shm *shm;
	struct xdg_wm_base *wm_base;
	struct wl_surface *surface;
	struct xdg_surface *xdg_surface;
	struct xdg_toplevel *toplevel;
	struct wl_buffer *buffer;
	int buf_w, buf_h;
	int width, height;   // wanted size (from configure, or --size)
	uint32_t colors[4];
	bool closed, configured, presented;
};

static volatile sig_atomic_t g_stop;

static void
on_signal(int sig)
{
	(void)sig;
	g_stop = 1;
}

static void
note(const char *fmt, int a, int b)
{
	printf(fmt, a, b);
	fflush(stdout);
}

static struct wl_buffer *
make_buffer(struct app *app, int w, int h)
{
	int stride = w * 4;
	size_t size = (size_t)stride * (size_t)h;
	int fd = memfd_create("psl-wl-fill", MFD_CLOEXEC);
	if (fd < 0 || ftruncate(fd, (off_t)size) < 0) {
		perror("psl-wl-fill: memfd");
		exit(1);
	}
	uint32_t *px = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
	if (px == MAP_FAILED) {
		perror("psl-wl-fill: mmap");
		exit(1);
	}
	for (int y = 0; y < h; y++) {
		for (int x = 0; x < w; x++) {
			int q = (y >= h / 2 ? 2 : 0) + (x >= w / 2 ? 1 : 0);
			px[y * w + x] = 0xff000000u | app->colors[q];
		}
	}
	munmap(px, size);
	struct wl_shm_pool *pool = wl_shm_create_pool(app->shm, fd, (int32_t)size);
	struct wl_buffer *buf = wl_shm_pool_create_buffer(pool, 0, w, h, stride, WL_SHM_FORMAT_XRGB8888);
	wl_shm_pool_destroy(pool);
	close(fd);
	return buf;
}

static void
frame_done(void *data, struct wl_callback *cb, uint32_t time)
{
	(void)time;
	struct app *app = data;
	wl_callback_destroy(cb);
	app->presented = true;
	note("psl-wl-fill: presented %dx%d\n", app->buf_w, app->buf_h);
}

static const struct wl_callback_listener frame_listener = {.done = frame_done};

static void
draw(struct app *app)
{
	if (app->buffer != NULL && app->buf_w == app->width && app->buf_h == app->height) {
		return;
	}
	if (app->buffer != NULL) {
		wl_buffer_destroy(app->buffer);
	}
	app->buffer = make_buffer(app, app->width, app->height);
	app->buf_w = app->width;
	app->buf_h = app->height;
	wl_surface_attach(app->surface, app->buffer, 0, 0);
	wl_surface_damage_buffer(app->surface, 0, 0, app->buf_w, app->buf_h);
	wl_callback_add_listener(wl_surface_frame(app->surface), &frame_listener, app);
	wl_surface_commit(app->surface);
}

static void
xdg_surface_configure(void *data, struct xdg_surface *xs, uint32_t serial)
{
	struct app *app = data;
	xdg_surface_ack_configure(xs, serial);
	app->configured = true;
	note("psl-wl-fill: configured %dx%d\n", app->width, app->height);
	draw(app);
}

static const struct xdg_surface_listener xdg_surface_listener = {.configure = xdg_surface_configure};

static void
toplevel_configure(void *data, struct xdg_toplevel *t, int32_t w, int32_t h, struct wl_array *states)
{
	(void)t;
	(void)states;
	struct app *app = data;
	if (w > 0 && h > 0) {
		app->width = w;
		app->height = h;
	}
}

static void
toplevel_close(void *data, struct xdg_toplevel *t)
{
	(void)t;
	((struct app *)data)->closed = true;
}

static void
toplevel_bounds(void *data, struct xdg_toplevel *t, int32_t w, int32_t h)
{
	(void)data;
	(void)t;
	(void)w;
	(void)h;
}

static void
toplevel_caps(void *data, struct xdg_toplevel *t, struct wl_array *caps)
{
	(void)data;
	(void)t;
	(void)caps;
}

static const struct xdg_toplevel_listener toplevel_listener = {
    .configure = toplevel_configure,
    .close = toplevel_close,
    .configure_bounds = toplevel_bounds,
    .wm_capabilities = toplevel_caps,
};

static void
wm_ping(void *data, struct xdg_wm_base *wm, uint32_t serial)
{
	(void)data;
	xdg_wm_base_pong(wm, serial);
}

static const struct xdg_wm_base_listener wm_listener = {.ping = wm_ping};

static void
registry_global(void *data, struct wl_registry *reg, uint32_t name, const char *iface, uint32_t version)
{
	struct app *app = data;
	if (strcmp(iface, wl_compositor_interface.name) == 0) {
		app->compositor = wl_registry_bind(reg, name, &wl_compositor_interface, version < 4 ? version : 4);
	} else if (strcmp(iface, wl_shm_interface.name) == 0) {
		app->shm = wl_registry_bind(reg, name, &wl_shm_interface, 1);
	} else if (strcmp(iface, xdg_wm_base_interface.name) == 0) {
		app->wm_base = wl_registry_bind(reg, name, &xdg_wm_base_interface, version < 4 ? version : 4);
		xdg_wm_base_add_listener(app->wm_base, &wm_listener, app);
	}
}

static void
registry_remove(void *data, struct wl_registry *reg, uint32_t name)
{
	(void)data;
	(void)reg;
	(void)name;
}

static const struct wl_registry_listener registry_listener = {.global = registry_global,
                                                              .global_remove = registry_remove};

static int
parse_colors(const char *s, uint32_t out[4])
{
	int n = 0;
	while (*s != '\0' && n < 4) {
		char *end;
		unsigned long v = strtoul(s, &end, 16);
		if (end - s != 6) {
			return -1;
		}
		out[n++] = (uint32_t)v;
		s = *end == ',' ? end + 1 : end;
		if (*end != ',' && *end != '\0') {
			return -1;
		}
	}
	if (n == 1) {
		out[1] = out[2] = out[3] = out[0];
	} else if (n != 4) {
		return -1;
	}
	return 0;
}

int
main(int argc, char **argv)
{
	struct app app = {.width = 640, .height = 480, .colors = {0xff0000, 0x00ff00, 0x0000ff, 0xffffff}};
	const char *app_id = "psl-wl-fill", *title = "psl-wl-fill";
	bool fullscreen = false;
	double seconds = 0;

	for (int i = 1; i < argc; i++) {
		const char *a = argv[i], *v = i + 1 < argc ? argv[i + 1] : NULL;
		if (!strcmp(a, "--fullscreen")) {
			fullscreen = true;
		} else if (!strcmp(a, "--app-id") && v) {
			app_id = v, i++;
		} else if (!strcmp(a, "--title") && v) {
			title = v, i++;
		} else if (!strcmp(a, "--seconds") && v) {
			seconds = atof(v), i++;
		} else if (!strcmp(a, "--size") && v && sscanf(v, "%dx%d", &app.width, &app.height) == 2) {
			i++;
		} else if (!strcmp(a, "--colors") && v && parse_colors(v, app.colors) == 0) {
			i++;
		} else {
			fprintf(stderr,
			        "usage: psl-wl-fill [--app-id ID] [--title T] [--colors RRGGBB[,x3 more]] [--size WxH] "
			        "[--fullscreen] [--seconds N]\n");
			return 2;
		}
	}

	struct sigaction sa = {.sa_handler = on_signal};
	sigaction(SIGINT, &sa, NULL);
	sigaction(SIGTERM, &sa, NULL);

	app.display = wl_display_connect(NULL);
	if (app.display == NULL) {
		fprintf(stderr, "psl-wl-fill: cannot connect to the Wayland display (WAYLAND_DISPLAY=%s): %s\n",
		        getenv("WAYLAND_DISPLAY") ? getenv("WAYLAND_DISPLAY") : "", strerror(errno));
		return 1;
	}
	struct wl_registry *reg = wl_display_get_registry(app.display);
	wl_registry_add_listener(reg, &registry_listener, &app);
	wl_display_roundtrip(app.display);
	if (app.compositor == NULL || app.shm == NULL || app.wm_base == NULL) {
		fprintf(stderr, "psl-wl-fill: compositor lacks wl_compositor / wl_shm / xdg_wm_base\n");
		return 1;
	}

	app.surface = wl_compositor_create_surface(app.compositor);
	app.xdg_surface = xdg_wm_base_get_xdg_surface(app.wm_base, app.surface);
	xdg_surface_add_listener(app.xdg_surface, &xdg_surface_listener, &app);
	app.toplevel = xdg_surface_get_toplevel(app.xdg_surface);
	xdg_toplevel_add_listener(app.toplevel, &toplevel_listener, &app);
	xdg_toplevel_set_app_id(app.toplevel, app_id);
	xdg_toplevel_set_title(app.toplevel, title);
	if (fullscreen) {
		xdg_toplevel_set_fullscreen(app.toplevel, NULL);
	}
	wl_surface_commit(app.surface);

	struct timespec t0;
	clock_gettime(CLOCK_MONOTONIC, &t0);
	while (!g_stop && !app.closed) {
		while (wl_display_prepare_read(app.display) != 0) {
			wl_display_dispatch_pending(app.display);
		}
		wl_display_flush(app.display);
		struct pollfd pfd = {.fd = wl_display_get_fd(app.display), .events = POLLIN};
		int r = poll(&pfd, 1, 200);
		if (r > 0) {
			wl_display_read_events(app.display);
		} else {
			wl_display_cancel_read(app.display);
		}
		if (wl_display_dispatch_pending(app.display) < 0) {
			fprintf(stderr, "psl-wl-fill: lost the Wayland connection\n");
			return 1;
		}
		if (seconds > 0) {
			struct timespec t;
			clock_gettime(CLOCK_MONOTONIC, &t);
			if ((double)(t.tv_sec - t0.tv_sec) + (double)(t.tv_nsec - t0.tv_nsec) / 1e9 >= seconds) {
				break;
			}
		}
	}
	printf("psl-wl-fill: exiting\n");
	return 0;
}
