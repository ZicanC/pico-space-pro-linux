// SPDX-License-Identifier: BSL-1.0
/*
 * psl-spaced - the spatial desktop daemon of PICO Space Linux.
 *
 * It puts ordinary Wayland windows into 3D space. The windows themselves are managed by the
 * session compositor (sway): every window lives fullscreen on its own headless output
 * ("virtual display"). psl-spaced
 *
 *   - captures each of those outputs with ext-image-copy-capture-v1 (wl_shm buffers),
 *   - uploads the pixels into an OpenXR swapchain (Vulkan, XR_KHR_vulkan_enable2),
 *   - submits one XrCompositionLayerQuad per window, so that the XR runtime (Monado) draws
 *     the windows for both eyes,
 *   - keeps the layout (pose, size, anchor, pin) of every window, changes it on request and
 *     saves it, so that a restarted session comes back with the same layout.
 *
 * Coordinates follow docs/simulator/conventions.md: right handed, metres, +X right, +Y up,
 * -Z forward; quaternions are x y z w. A window pose is the pose of the "window frame"
 * (origin in the window centre, +X right, +Y up, the window faces +Z), which is exactly an
 * OpenXR quad layer pose. anchor=room poses are relative to the room frame (OpenXR STAGE),
 * anchor=head poses are relative to the headset frame (OpenXR VIEW).
 *
 * Environment blend mode: by default the first mode the runtime reports (its preference) out of
 * ALPHA_BLEND and OPAQUE. A runtime that composes over a camera picture (Monado with
 * PICO_SWAN_MR=1) prefers ALPHA_BLEND: the windows are then opaque rectangles on a transparent
 * background. PSL_SPACED_BLEND=opaque|alpha|auto overrides the choice.
 *
 * Control: one text command per connection on a unix socket, see handle_command().
 * Layout file: text, one "window key=value ..." line per window, see layout_save().
 *
 * With PSL_SPACED_SHELL=1 the rules of the spatial shell (shell.h, desktop/docs/05-shell.md) take the
 * place of the layout file and of the rules for grabbing windows in space.h.
 *
 * Usage: psl-spaced [--socket PATH] [--layout PATH] [--default-layout PATH]
 *                   [--attach-state PATH] [--frame-log PATH]
 *        psl-spaced --check-layout PATH     parse a layout file, print it, exit 0 if well formed
 *
 * --frame-log (or the environment variable PSL_SPACED_FRAME_LOG) names a JSON Lines file that
 * gets one record per submitted frame: time, head pose, eye views and the pose of every window.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#include <wayland-client.h>
#include "ext-image-capture-source-v1-client-protocol.h"
#include "ext-image-copy-capture-v1-client-protocol.h"
#include "virtual-keyboard-unstable-v1-client-protocol.h"
#include "wlr-virtual-pointer-unstable-v1-client-protocol.h"
#include "xdg-shell-client-protocol.h"

#include <vulkan/vulkan.h>
#define XR_USE_GRAPHICS_API_VULKAN
#include <openxr/openxr.h>
#include <openxr/openxr_platform.h>

#include "../shell-proto/shell_proto.h"
#include "environment.h"
#include "shell_core.h"
#include "shell_motion.h"
#include "surround.h"

#define MAX_WINDOWS 16
#define MAX_OUTPUTS 32
#define MAX_IMAGES 16
#define NVIEWS 2
#define MIN_WIDTH_M 0.10
#define MAX_WIDTH_M 5.00
// Every window gets a swapchain of at least this size as soon as the session exists, and shows
// its content in a sub-rectangle of it. Changing the pixel size of a window then needs no new
// swapchain. Creating one while the runtime is busy with a slow frame can time out in the
// runtime (Monado waits 10 s unless PSL_VK_CMD_WAIT_ATTEMPTS says otherwise; a software-rendered
// frame on the DRM lease path takes longer), and a failed creation is fatal here: the service
// manager restarts this program. Windows that are not in the layout when the session starts
// (launcher, keyboard panel, notifications) still get their swapchain while frames are made.
#define SC_MIN_W 2048
#define SC_MIN_H 1536
// The window with this id is the notification panel: the session shows the virtual display of
// the notification daemon as this window while there is a notification. It is drawn on top of
// the application windows, follows the head unless it is moved elsewhere, and rays do not hit it.
#define NOTE_ID "notifications"
#define NOTE_W 480
#define NOTE_H 160

enum anchor
{
	ANCHOR_ROOM,
	ANCHOR_HEAD,
	ANCHOR_PLANE, // relative to a plane of the room file, see space.h
};

struct output
{
	bool used;
	uint32_t global_name;
	struct wl_output *wl_output;
	char name[64];
};

// Memory the pictures are written to before they are copied into a swapchain image.
struct staging
{
	VkBuffer buffer;
	VkDeviceMemory memory;
	uint8_t *map;
	size_t size;
};

struct window
{
	bool used;
	char id[32];

	// layout (saved)
	enum anchor anchor;
	char plane[48]; // anchor == ANCHOR_PLANE: the id of the plane
	bool pinned;
	bool builtin; // drawn by this program (the on-screen keyboard), not captured from an output
	bool hidden;
	double pos[3];
	double ori[4]; // x y z w
	double width_m;
	int want_w, want_h; // pixel size the session should give the window's output

	// attachment (not saved in the layout; kept in the attach state file)
	char output_name[64];
	struct output *out;

	// capture
	struct ext_image_capture_source_v1 *source;
	struct ext_image_copy_capture_session_v1 *session;
	struct ext_image_copy_capture_frame_v1 *frame;
	uint32_t cons_w, cons_h; // constraints announced by the compositor
	bool cons_shm_ok;        // an XRGB8888 / ARGB8888 shm format was offered
	uint32_t cons_format;
	bool cons_done;
	struct wl_shm_pool *shm_pool; // the memory of wlbuf; it only grows, a smaller picture uses a part of it
	struct wl_buffer *wlbuf;
	uint8_t *shm_data;
	size_t shm_size;
	uint32_t buf_w, buf_h;
	uint8_t *pixels; // last complete capture, BGRX, pix_w x pix_h
	size_t pix_size; // bytes allocated for it
	uint32_t pix_w, pix_h;
	bool dirty; // pixels changed since the last upload
	unsigned long captures;
	struct timespec retry_at;
	bool want_retry;

	// OpenXR
	XrSwapchain swapchain;
	uint32_t cap_w, cap_h; // size of the swapchain images
	uint32_t sc_w, sc_h;   // size of the content in them (the sub-rectangle that is shown)
	uint32_t image_count;
	VkImage images[MAX_IMAGES];
	struct staging staging;
	bool has_image;
	unsigned long uploads;
};

struct vk
{
	VkInstance instance;
	VkPhysicalDevice phys;
	bool cpu; // the device is a program that runs on the CPU
	VkDevice device;
	uint32_t queue_family;
	VkQueue queue;
	VkCommandPool pool;
	VkCommandBuffer cmd;
};

static struct
{
	bool shell; // PSL_SPACED_SHELL=1: the rules of shell.h
	bool view;  // PSL_SPACED_VIEW=1: a window on the screen in place of the headset, view.h

	// paths
	char socket_path[256], layout_path[256], default_layout_path[256], attach_path[256], frame_log_path[256];
	FILE *frame_log;

	// wayland
	struct wl_display *display;
	struct wl_registry *registry;
	struct wl_shm *shm;
	struct wl_seat *seat;
	struct zwp_virtual_keyboard_manager_v1 *vkbd_mgr;
	struct zwlr_virtual_pointer_manager_v1 *vptr_mgr; // shell only
	struct ext_output_image_capture_source_manager_v1 *source_mgr;
	struct ext_image_copy_capture_manager_v1 *copy_mgr;
	struct output outputs[MAX_OUTPUTS];

	struct window windows[MAX_WINDOWS];
	const char *layout_source; // "file", "default", "builtin", "shell"
	char layout_note[512];

	// control socket
	int listen_fd;

	// OpenXR
	XrInstance instance;
	XrSystemId system;
	XrSession session;
	XrSpace stage_space, view_space;
	const char *room_space_name; // "stage" or "local"
	bool xr_ready, session_running, exit_requested;
	int64_t format;
	bool format_bgra;
	XrEnvironmentBlendMode blend_mode; // what xrEndFrame is called with
	char blend_modes[64];              // what the runtime offers, in its order of preference
	struct vk vk;
	unsigned long frames;
	struct timespec xr_retry_at;
	char runtime_name[XR_MAX_RUNTIME_NAME_SIZE];
	char system_name[XR_MAX_SYSTEM_NAME_SIZE];

	// last located head pose (VIEW in the room space) and views (in VIEW space)
	bool head_valid;
	XrPosef head;
	XrView views[NVIEWS];
	bool views_valid;
	uint32_t view_w[NVIEWS], view_h[NVIEWS];
} g;

static volatile sig_atomic_t g_stop;

static void
on_signal(int sig)
{
	(void)sig;
	g_stop = 1;
}

static void
logmsg(const char *fmt, ...)
{
	va_list ap;
	va_start(ap, fmt);
	fputs("psl-spaced: ", stdout);
	vprintf(fmt, ap);
	fputc('\n', stdout);
	va_end(ap);
}

#define DIE(...)                                                                                                       \
	do {                                                                                                           \
		fprintf(stderr, "psl-spaced: error: " __VA_ARGS__);                                                    \
		fprintf(stderr, "\n");                                                                                 \
		exit(1);                                                                                               \
	} while (0)

static struct timespec
now_mono(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return ts;
}

static int64_t
ts_ns(struct timespec ts)
{
	return (int64_t)ts.tv_sec * 1000000000ll + ts.tv_nsec;
}

/*
 * Quaternion helpers (x y z w).
 */

static void
quat_mul(const double a[4], const double b[4], double out[4])
{
	double r[4];
	r[0] = a[3] * b[0] + a[0] * b[3] + a[1] * b[2] - a[2] * b[1];
	r[1] = a[3] * b[1] - a[0] * b[2] + a[1] * b[3] + a[2] * b[0];
	r[2] = a[3] * b[2] + a[0] * b[1] - a[1] * b[0] + a[2] * b[3];
	r[3] = a[3] * b[3] - a[0] * b[0] - a[1] * b[1] - a[2] * b[2];
	memcpy(out, r, sizeof(r));
}

static void
quat_normalize(double q[4])
{
	double n = sqrt(q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3]);
	if (n < 1e-9) {
		q[0] = q[1] = q[2] = 0;
		q[3] = 1;
		return;
	}
	for (int i = 0; i < 4; i++) {
		q[i] /= n;
	}
}

static void
quat_rotate(const double q[4], const double v[3], double out[3])
{
	// v' = q v q*
	double qv[4] = {v[0], v[1], v[2], 0}, qc[4] = {-q[0], -q[1], -q[2], q[3]}, t[4], r[4];
	quat_mul(q, qv, t);
	quat_mul(t, qc, r);
	out[0] = r[0];
	out[1] = r[1];
	out[2] = r[2];
}

// Rotation by yaw about +Y, then pitch about the rotated +X (degrees).
static void
quat_from_yaw_pitch(double yaw_deg, double pitch_deg, double out[4])
{
	double y = yaw_deg * M_PI / 360.0, p = pitch_deg * M_PI / 360.0;
	double qy[4] = {0, sin(y), 0, cos(y)}, qp[4] = {sin(p), 0, 0, cos(p)};
	quat_mul(qy, qp, out);
	quat_normalize(out);
}

/*
 * Layout.
 */

static struct window *
window_find(const char *id)
{
	for (int i = 0; i < MAX_WINDOWS; i++) {
		if (g.windows[i].used && !strcmp(g.windows[i].id, id)) {
			return &g.windows[i];
		}
	}
	return NULL;
}

static bool
id_ok(const char *id)
{
	size_t n = strlen(id);
	if (n == 0 || n >= sizeof(((struct window *)0)->id)) {
		return false;
	}
	for (size_t i = 0; i < n; i++) {
		char c = id[i];
		if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '-' || c == '_')) {
			return false;
		}
	}
	return true;
}

static int
window_index(const struct window *w)
{
	return (int)(w - g.windows);
}

// A window that is not in the layout: put it on an arc in front of the room origin, 1.5 m
// away at 1.5 m height, one slot per window index.
static void
window_auto_place(struct window *w)
{
	static const double az_deg[] = {0, 32, -32, 64, -64, 96, -96, 128, -128};
	int k = window_index(w) % (int)(sizeof(az_deg) / sizeof(az_deg[0]));
	double az = az_deg[k] * M_PI / 180.0, r = 1.5;
	w->anchor = ANCHOR_ROOM;
	w->pinned = false;
	w->pos[0] = -r * sin(az);
	w->pos[1] = 1.5;
	w->pos[2] = -r * cos(az);
	quat_from_yaw_pitch(az_deg[k], 0, w->ori);
	w->width_m = 0.8;
	w->want_w = 1280;
	w->want_h = 800;
}

static bool
window_is_note(const struct window *w)
{
	return !strcmp(w->id, NOTE_ID);
}

static struct window *
window_create(const char *id)
{
	for (int i = 0; i < MAX_WINDOWS; i++) {
		if (!g.windows[i].used) {
			struct window *w = &g.windows[i];
			memset(w, 0, sizeof(*w));
			w->used = true;
			snprintf(w->id, sizeof(w->id), "%s", id);
			window_auto_place(w);
			if (window_is_note(w)) { // up and to the right in the field of view, one metre away
				w->anchor = ANCHOR_HEAD;
				w->pos[0] = 0.38;
				w->pos[1] = 0.33;
				w->pos[2] = -1.00;
				w->ori[0] = w->ori[1] = w->ori[2] = 0;
				w->ori[3] = 1;
				w->width_m = 0.36;
				w->want_w = NOTE_W;
				w->want_h = NOTE_H;
			}
			return w;
		}
	}
	return NULL;
}

// Parse the layout text. Returns the number of windows read, -1 if the file cannot be opened,
// -2 if a line is malformed (nothing is kept in that case).
static int
layout_parse(const char *path, struct window *out, int max)
{
	FILE *f = fopen(path, "r");
	if (!f) {
		return -1;
	}
	char line[512];
	int n = 0;
	bool bad = false, header = false;
	while (fgets(line, sizeof(line), f)) {
		char *s = line + strspn(line, " \t");
		if (!strncmp(s, "# psl-desktop layout v1", 23)) {
			header = true;
		}
		if (*s == '#' || *s == '\n' || *s == 0) {
			continue;
		}
		if (strncmp(s, "window ", 7) || n >= max) {
			bad = true;
			break;
		}
		struct window w = {0};
		w.used = true;
		w.ori[3] = 1;
		w.width_m = 0.8;
		w.want_w = 1280;
		w.want_h = 800;
		unsigned seen = 0;
		for (char *tok = strtok(s + 7, " \t\n"); tok; tok = strtok(NULL, " \t\n")) {
			char *eq = strchr(tok, '=');
			if (!eq) {
				bad = true;
				break;
			}
			*eq = 0;
			const char *k = tok, *v = eq + 1;
			if (!strcmp(k, "id") && id_ok(v)) {
				snprintf(w.id, sizeof(w.id), "%s", v);
				seen |= 1;
			} else if (!strcmp(k, "anchor") && (!strcmp(v, "room") || !strcmp(v, "head"))) {
				w.anchor = !strcmp(v, "head") ? ANCHOR_HEAD : ANCHOR_ROOM;
			} else if (!strcmp(k, "anchor") && !strncmp(v, "plane:", 6) && v[6] && strlen(v + 6) < sizeof(w.plane)) {
				w.anchor = ANCHOR_PLANE;
				snprintf(w.plane, sizeof(w.plane), "%s", v + 6);
			} else if (!strcmp(k, "pinned") && (!strcmp(v, "0") || !strcmp(v, "1"))) {
				w.pinned = v[0] == '1';
			} else if (!strcmp(k, "pos") && sscanf(v, "%lf,%lf,%lf", &w.pos[0], &w.pos[1], &w.pos[2]) == 3) {
				seen |= 2;
			} else if (!strcmp(k, "ori") &&
			           sscanf(v, "%lf,%lf,%lf,%lf", &w.ori[0], &w.ori[1], &w.ori[2], &w.ori[3]) == 4) {
				seen |= 4;
			} else if (!strcmp(k, "width") && sscanf(v, "%lf", &w.width_m) == 1 && w.width_m >= MIN_WIDTH_M &&
			           w.width_m <= MAX_WIDTH_M) {
				seen |= 8;
			} else if (!strcmp(k, "pixels") && sscanf(v, "%dx%d", &w.want_w, &w.want_h) == 2 && w.want_w >= 64 &&
			           w.want_h >= 64 && w.want_w <= 8192 && w.want_h <= 8192) {
				seen |= 16;
			} else {
				bad = true;
				break;
			}
		}
		if (bad || seen != 31) {
			bad = true;
			break;
		}
		for (int i = 0; i < 3; i++) {
			if (!isfinite(w.pos[i])) {
				bad = true;
			}
		}
		quat_normalize(w.ori);
		for (int i = 0; i < n; i++) {
			if (!strcmp(out[i].id, w.id)) {
				bad = true;
			}
		}
		if (bad) {
			break;
		}
		out[n++] = w;
	}
	fclose(f);
	if (bad || !header) {
		return -2;
	}
	return n;
}

static void
layout_load(void)
{
	static struct window tmp[MAX_WINDOWS];
	int n = layout_parse(g.layout_path, tmp, MAX_WINDOWS);
	if (n >= 0) {
		g.layout_source = "file";
		snprintf(g.layout_note, sizeof(g.layout_note), "%d windows from %s", n, g.layout_path);
	} else {
		const char *why = n == -1 ? "missing" : "malformed";
		int m = layout_parse(g.default_layout_path, tmp, MAX_WINDOWS);
		if (m >= 0) {
			g.layout_source = "default";
			snprintf(g.layout_note, sizeof(g.layout_note), "layout file %s, %d windows from the default layout", why,
			         m);
			n = m;
		} else {
			g.layout_source = "builtin";
			snprintf(g.layout_note, sizeof(g.layout_note),
			         "layout file %s, default layout %s, windows are placed automatically", why,
			         m == -1 ? "missing" : "malformed");
			n = 0;
		}
	}
	memset(g.windows, 0, sizeof(g.windows));
	for (int i = 0; i < n; i++) {
		g.windows[i] = tmp[i];
	}
	logmsg("layout: source %s (%s)", g.layout_source, g.layout_note);
}

static void
mkdir_parents(const char *path)
{
	char tmp[256];
	snprintf(tmp, sizeof(tmp), "%s", path);
	for (char *p = tmp + 1; *p; p++) {
		if (*p == '/') {
			*p = 0;
			mkdir(tmp, 0755);
			*p = '/';
		}
	}
}

static void
window_format(const struct window *w, char *buf, size_t n)
{
	snprintf(buf, n, "window id=%s anchor=%s%s pinned=%d pos=%.6f,%.6f,%.6f ori=%.6f,%.6f,%.6f,%.6f width=%.6f pixels=%dx%d",
	         w->id, w->anchor == ANCHOR_HEAD ? "head" : w->anchor == ANCHOR_PLANE ? "plane:" : "room",
	         w->anchor == ANCHOR_PLANE ? w->plane : "", w->pinned ? 1 : 0, w->pos[0], w->pos[1], w->pos[2],
	         w->ori[0], w->ori[1], w->ori[2], w->ori[3], w->width_m, w->want_w, w->want_h);
}

// Write the layout: temporary file, fsync, rename.
static bool
layout_save(void)
{
	if (g.shell) {
		return true; // the file belongs to the classic rules
	}
	char tmp[300], line[512];
	mkdir_parents(g.layout_path);
	snprintf(tmp, sizeof(tmp), "%s.tmp", g.layout_path);
	FILE *f = fopen(tmp, "w");
	if (!f) {
		logmsg("layout: cannot write %s: %s", tmp, strerror(errno));
		return false;
	}
	fprintf(f, "# psl-desktop layout v1\n");
	fprintf(f, "# One line per window. pos is in metres, ori is a quaternion x,y,z,w, width is the width of\n");
	fprintf(f, "# the window in space in metres, pixels is the size of its virtual display.\n");
	for (int i = 0; i < MAX_WINDOWS; i++) {
		if (g.windows[i].used) {
			window_format(&g.windows[i], line, sizeof(line));
			fprintf(f, "%s\n", line);
		}
	}
	fflush(f);
	fsync(fileno(f));
	fclose(f);
	if (rename(tmp, g.layout_path) != 0) {
		logmsg("layout: cannot rename %s: %s", tmp, strerror(errno));
		return false;
	}
	return true;
}

static void
attach_state_save(void)
{
	if (!g.attach_path[0]) {
		return;
	}
	char tmp[300];
	mkdir_parents(g.attach_path);
	snprintf(tmp, sizeof(tmp), "%s.tmp", g.attach_path);
	FILE *f = fopen(tmp, "w");
	if (!f) {
		return;
	}
	for (int i = 0; i < MAX_WINDOWS; i++) {
		if (g.windows[i].used && g.windows[i].output_name[0]) {
			fprintf(f, "%s %s\n", g.windows[i].id, g.windows[i].output_name);
		}
	}
	fclose(f);
	rename(tmp, g.attach_path);
}

/*
 * Capture (ext-image-copy-capture-v1).
 */

struct reply;
static void window_capture_start(struct window *w);
static void window_request_frame(struct window *w);

static void
window_buffer_free(struct window *w)
{
	if (w->wlbuf) {
		wl_buffer_destroy(w->wlbuf);
		w->wlbuf = NULL;
	}
	if (w->shm_pool) {
		wl_shm_pool_destroy(w->shm_pool);
		w->shm_pool = NULL;
		munmap(w->shm_data, w->shm_size);
		w->shm_data = NULL;
	}
	w->shm_size = 0;
	w->buf_w = w->buf_h = 0;
}

static void
window_capture_stop(struct window *w)
{
	if (w->frame) {
		ext_image_copy_capture_frame_v1_destroy(w->frame);
		w->frame = NULL;
	}
	if (w->session) {
		ext_image_copy_capture_session_v1_destroy(w->session);
		w->session = NULL;
	}
	if (w->source) {
		ext_image_capture_source_v1_destroy(w->source);
		w->source = NULL;
	}
	window_buffer_free(w);
	w->cons_done = false;
	w->cons_shm_ok = false;
	w->want_retry = false;
}

static void
window_retry_later(struct window *w, long ms)
{
	w->retry_at = now_mono();
	w->retry_at.tv_nsec += (ms % 1000) * 1000000l;
	w->retry_at.tv_sec += ms / 1000 + w->retry_at.tv_nsec / 1000000000l;
	w->retry_at.tv_nsec %= 1000000000l;
	w->want_retry = true;
}

static bool
window_make_buffer(struct window *w)
{
	if (w->wlbuf && w->buf_w == w->cons_w && w->buf_h == w->cons_h) {
		return true;
	}
	size_t stride = (size_t)w->cons_w * 4, size = stride * w->cons_h;
	if (size > w->shm_size) {
		window_buffer_free(w);
		int fd = memfd_create("psl-spaced-capture", MFD_CLOEXEC);
		if (fd < 0 || ftruncate(fd, (off_t)size) != 0) {
			logmsg("window %s: cannot allocate a %ux%u capture buffer: %s", w->id, w->cons_w, w->cons_h, strerror(errno));
			if (fd >= 0) {
				close(fd);
			}
			return false;
		}
		void *map = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
		if (map == MAP_FAILED) {
			close(fd);
			return false;
		}
		w->shm_pool = wl_shm_create_pool(g.shm, fd, (int32_t)size);
		close(fd);
		w->shm_data = map;
		w->shm_size = size;
	}
	if (w->wlbuf) {
		wl_buffer_destroy(w->wlbuf);
	}
	w->wlbuf = wl_shm_pool_create_buffer(w->shm_pool, 0, (int32_t)w->cons_w, (int32_t)w->cons_h, (int32_t)stride, w->cons_format);
	w->buf_w = w->cons_w;
	w->buf_h = w->cons_h;
	return true;
}

static void
frame_transform(void *data, struct ext_image_copy_capture_frame_v1 *frame, uint32_t transform)
{
	(void)data;
	(void)frame;
	(void)transform;
}

static void
frame_damage(void *data, struct ext_image_copy_capture_frame_v1 *frame, int32_t x, int32_t y, int32_t width, int32_t height)
{
	(void)data;
	(void)frame;
	(void)x;
	(void)y;
	(void)width;
	(void)height;
}

static void
frame_presentation_time(void *data, struct ext_image_copy_capture_frame_v1 *frame, uint32_t hi, uint32_t lo, uint32_t nsec)
{
	(void)data;
	(void)frame;
	(void)hi;
	(void)lo;
	(void)nsec;
}

static void
frame_ready(void *data, struct ext_image_copy_capture_frame_v1 *frame)
{
	(void)frame;
	struct window *w = data;
	size_t size = (size_t)w->buf_w * w->buf_h * 4;
	if (size > w->pix_size) {
		free(w->pixels);
		w->pixels = malloc(size);
		w->pix_size = w->pixels ? size : 0;
	}
	w->pix_w = w->buf_w;
	w->pix_h = w->buf_h;
	if (w->pixels) {
		memcpy(w->pixels, w->shm_data, size);
		w->dirty = true;
		w->captures++;
		if (w->captures == 1) {
			logmsg("window %s: first capture of %s, %ux%u", w->id, w->output_name, w->buf_w, w->buf_h);
		}
	}
	ext_image_copy_capture_frame_v1_destroy(w->frame);
	w->frame = NULL;
	window_request_frame(w);
}

static void
frame_failed(void *data, struct ext_image_copy_capture_frame_v1 *frame, uint32_t reason)
{
	(void)frame;
	struct window *w = data;
	ext_image_copy_capture_frame_v1_destroy(w->frame);
	w->frame = NULL;
	if (reason == EXT_IMAGE_COPY_CAPTURE_FRAME_V1_FAILURE_REASON_STOPPED) {
		logmsg("window %s: capture of %s stopped", w->id, w->output_name);
		window_capture_stop(w);
		return;
	}
	// buffer_constraints: new constraints follow (session done event). unknown: try again shortly.
	window_retry_later(w, reason == EXT_IMAGE_COPY_CAPTURE_FRAME_V1_FAILURE_REASON_BUFFER_CONSTRAINTS ? 50 : 500);
}

static const struct ext_image_copy_capture_frame_v1_listener frame_listener = {
    .transform = frame_transform,
    .damage = frame_damage,
    .presentation_time = frame_presentation_time,
    .ready = frame_ready,
    .failed = frame_failed,
};

static void
window_request_frame(struct window *w)
{
	if (!w->session || w->frame || !w->cons_done) {
		return;
	}
	if (!w->cons_shm_ok || w->cons_w == 0 || w->cons_h == 0) {
		logmsg("window %s: the compositor offers no XRGB8888 / ARGB8888 shm buffers for %s", w->id, w->output_name);
		return;
	}
	if (!window_make_buffer(w)) {
		window_retry_later(w, 1000);
		return;
	}
	w->frame = ext_image_copy_capture_session_v1_create_frame(w->session);
	ext_image_copy_capture_frame_v1_add_listener(w->frame, &frame_listener, w);
	ext_image_copy_capture_frame_v1_attach_buffer(w->frame, w->wlbuf);
	ext_image_copy_capture_frame_v1_damage_buffer(w->frame, 0, 0, (int32_t)w->buf_w, (int32_t)w->buf_h);
	ext_image_copy_capture_frame_v1_capture(w->frame);
}

static void
session_buffer_size(void *data, struct ext_image_copy_capture_session_v1 *session, uint32_t width, uint32_t height)
{
	(void)session;
	struct window *w = data;
	if (w->cons_done) { // a new round of constraints
		w->cons_done = false;
		w->cons_shm_ok = false;
	}
	w->cons_w = width;
	w->cons_h = height;
}

static void
session_shm_format(void *data, struct ext_image_copy_capture_session_v1 *session, uint32_t format)
{
	(void)session;
	struct window *w = data;
	if (w->cons_done) {
		w->cons_done = false;
		w->cons_shm_ok = false;
	}
	// Both are B, G, R, X/A in memory; alpha is ignored when the layer is submitted.
	if (format == WL_SHM_FORMAT_XRGB8888 || (format == WL_SHM_FORMAT_ARGB8888 && !w->cons_shm_ok)) {
		w->cons_format = format;
		w->cons_shm_ok = true;
	}
}

static void
session_dmabuf_device(void *data, struct ext_image_copy_capture_session_v1 *session, struct wl_array *device)
{
	(void)data;
	(void)session;
	(void)device;
}

static void
session_dmabuf_format(void *data, struct ext_image_copy_capture_session_v1 *session, uint32_t format, struct wl_array *modifiers)
{
	(void)data;
	(void)session;
	(void)format;
	(void)modifiers;
}

static void
session_done(void *data, struct ext_image_copy_capture_session_v1 *session)
{
	(void)session;
	struct window *w = data;
	w->cons_done = true;
	if (!w->frame) {
		w->want_retry = false;
		window_request_frame(w);
	}
}

static void
session_stopped(void *data, struct ext_image_copy_capture_session_v1 *session)
{
	(void)session;
	struct window *w = data;
	logmsg("window %s: capture session of %s stopped", w->id, w->output_name);
	window_capture_stop(w);
}

static const struct ext_image_copy_capture_session_v1_listener session_listener = {
    .buffer_size = session_buffer_size,
    .shm_format = session_shm_format,
    .dmabuf_device = session_dmabuf_device,
    .dmabuf_format = session_dmabuf_format,
    .done = session_done,
    .stopped = session_stopped,
};

static void
window_capture_start(struct window *w)
{
	if (w->session || !w->out || !g.source_mgr || !g.copy_mgr || !g.shm) {
		return;
	}
	w->source = ext_output_image_capture_source_manager_v1_create_source(g.source_mgr, w->out->wl_output);
	// The shell clicks with a pointer nobody should see.
	uint32_t options = g.shell ? 0 : EXT_IMAGE_COPY_CAPTURE_MANAGER_V1_OPTIONS_PAINT_CURSORS;
	w->session = ext_image_copy_capture_manager_v1_create_session(g.copy_mgr, w->source, options);
	ext_image_copy_capture_session_v1_add_listener(w->session, &session_listener, w);
	logmsg("window %s: capturing output %s", w->id, w->output_name);
}

// Connect windows to outputs by name (after an attach, or when an output appears / gets its name).
static void
windows_bind_outputs(void)
{
	for (int i = 0; i < MAX_WINDOWS; i++) {
		struct window *w = &g.windows[i];
		if (!w->used || !w->output_name[0] || w->out) {
			continue;
		}
		for (int k = 0; k < MAX_OUTPUTS; k++) {
			if (g.outputs[k].used && !strcmp(g.outputs[k].name, w->output_name)) {
				w->out = &g.outputs[k];
				window_capture_start(w);
				break;
			}
		}
	}
}

static void
window_detach(struct window *w)
{
	window_capture_stop(w);
	w->out = NULL;
	w->output_name[0] = 0;
}

// Implemented in shell.h (the spatial shell).
static void sh_window_remove(struct window *w);
static void sh_xr_ready(void);
static void sh_xr_frame(void);
static bool sh_command(const char *line, struct reply *r);
static nfds_t sh_poll_fds(struct pollfd *fds);
static void sh_pump(void);
static void sh_start(void);
static void sh_stop(void);
// view.h
static void vw_start(void);
static void vw_global(struct wl_registry *registry, uint32_t name, const char *interface, uint32_t version);
static void vw_open(void);
static void vw_frame(void);
static bool vw_command(const char *line, struct reply *r);
static void vw_stop(void);
static XrResult vw_chain_make(uint32_t w, uint32_t h, XrSwapchain *out);
static void vw_chain_free(XrSwapchain handle);
static void vw_chain_write(XrSwapchain handle, const struct staging *st, const VkBufferImageCopy *region);

/*
 * Wayland globals.
 */

static void
output_geometry(void *data, struct wl_output *o, int32_t x, int32_t y, int32_t pw, int32_t ph, int32_t subpixel,
                const char *make, const char *model, int32_t transform)
{
	(void)data, (void)o, (void)x, (void)y, (void)pw, (void)ph, (void)subpixel, (void)make, (void)model, (void)transform;
}

static void
output_mode(void *data, struct wl_output *o, uint32_t flags, int32_t width, int32_t height, int32_t refresh)
{
	(void)data, (void)o, (void)flags, (void)width, (void)height, (void)refresh;
}

static void
output_done(void *data, struct wl_output *o)
{
	(void)data, (void)o;
	windows_bind_outputs();
}

static void
output_scale(void *data, struct wl_output *o, int32_t factor)
{
	(void)data, (void)o, (void)factor;
}

static void
output_name(void *data, struct wl_output *o, const char *name)
{
	(void)o;
	struct output *out = data;
	snprintf(out->name, sizeof(out->name), "%s", name);
}

static void
output_description(void *data, struct wl_output *o, const char *description)
{
	(void)data, (void)o, (void)description;
}

static const struct wl_output_listener output_listener = {
    .geometry = output_geometry,
    .mode = output_mode,
    .done = output_done,
    .scale = output_scale,
    .name = output_name,
    .description = output_description,
};

static void
registry_global(void *data, struct wl_registry *registry, uint32_t name, const char *interface, uint32_t version)
{
	(void)data;
	if (g.view) {
		vw_global(registry, name, interface, version);
	}
	if (!strcmp(interface, wl_shm_interface.name)) {
		g.shm = wl_registry_bind(registry, name, &wl_shm_interface, 1);
	} else if (!strcmp(interface, ext_output_image_capture_source_manager_v1_interface.name)) {
		g.source_mgr = wl_registry_bind(registry, name, &ext_output_image_capture_source_manager_v1_interface, 1);
	} else if (!strcmp(interface, ext_image_copy_capture_manager_v1_interface.name)) {
		g.copy_mgr = wl_registry_bind(registry, name, &ext_image_copy_capture_manager_v1_interface, 1);
	} else if (!strcmp(interface, wl_seat_interface.name) && !g.seat) {
		g.seat = wl_registry_bind(registry, name, &wl_seat_interface, 1);
	} else if (!strcmp(interface, zwp_virtual_keyboard_manager_v1_interface.name)) {
		g.vkbd_mgr = wl_registry_bind(registry, name, &zwp_virtual_keyboard_manager_v1_interface, 1);
	} else if (g.shell && !strcmp(interface, zwlr_virtual_pointer_manager_v1_interface.name) && version >= 2) {
		g.vptr_mgr = wl_registry_bind(registry, name, &zwlr_virtual_pointer_manager_v1_interface, 2);
	} else if (!strcmp(interface, wl_output_interface.name) && version >= 4) {
		for (int i = 0; i < MAX_OUTPUTS; i++) {
			if (!g.outputs[i].used) {
				struct output *out = &g.outputs[i];
				memset(out, 0, sizeof(*out));
				out->used = true;
				out->global_name = name;
				out->wl_output = wl_registry_bind(registry, name, &wl_output_interface, 4);
				wl_output_add_listener(out->wl_output, &output_listener, out);
				break;
			}
		}
	}
}

static void
registry_global_remove(void *data, struct wl_registry *registry, uint32_t name)
{
	(void)data;
	(void)registry;
	for (int i = 0; i < MAX_OUTPUTS; i++) {
		struct output *out = &g.outputs[i];
		if (out->used && out->global_name == name) {
			for (int k = 0; k < MAX_WINDOWS; k++) {
				if (g.windows[k].used && g.windows[k].out == out) {
					logmsg("window %s: output %s is gone", g.windows[k].id, out->name);
					window_capture_stop(&g.windows[k]);
					g.windows[k].out = NULL; // output_name stays: re-bind if it comes back
					if (g.shell) {
						sh_window_remove(&g.windows[k]);
					}
				}
			}
			wl_output_destroy(out->wl_output);
			out->used = false;
		}
	}
}

static const struct wl_registry_listener registry_listener = {
    .global = registry_global,
    .global_remove = registry_global_remove,
};

/*
 * OpenXR / Vulkan.
 */

// Implemented in space.h (simulation clock, input, interaction, plane anchors).
static uint32_t sp_extensions(const char **names, uint32_t cap);
static void sp_input_setup(void);
static void sp_clock_open(void);
static void sp_session_state(XrSessionState state);
static void sp_frame_begin(bool should_render);
static void sp_tick(void);
static void sp_frame_input(XrTime time);
static void sp_frame_log(FILE *f);
static bool sp_layer_pose(const struct window *w, XrPosef *pose, bool *view_space);
static void sp_window_gone(const struct window *w);
static void sp_event_window_changed(const struct window *w);
static void default_path(char *out, size_t n, const char *env, const char *fallback_home_rel, const char *leaf);
static void pump(int timeout_ms);

static bool
xr_ok(XrResult r, const char *what)
{
	if (XR_SUCCEEDED(r)) {
		return true;
	}
	char buf[XR_MAX_RESULT_STRING_SIZE] = "?";
	if (g.instance != XR_NULL_HANDLE) {
		xrResultToString(g.instance, r, buf);
	}
	logmsg("%s failed: %s (%d)", what, buf, (int)r);
	return false;
}

// After the instance exists an OpenXR or Vulkan failure is fatal: exit and let the service
// manager start us again (the attach state file brings the windows back).
#define XR_MUST(call, what)                                                                                            \
	do {                                                                                                           \
		if (!xr_ok((call), (what))) {                                                                          \
			exit(1);                                                                                       \
		}                                                                                                      \
	} while (0)

static void
vk_must(VkResult r, const char *what)
{
	if (r != VK_SUCCESS) {
		DIE("%s failed: VkResult %d", what, (int)r);
	}
}

static uint32_t
find_memory_type(VkPhysicalDevice phys, uint32_t bits, VkMemoryPropertyFlags want)
{
	VkPhysicalDeviceMemoryProperties mp;
	vkGetPhysicalDeviceMemoryProperties(phys, &mp);
	for (uint32_t i = 0; i < mp.memoryTypeCount; i++) {
		if ((bits & (1u << i)) && (mp.memoryTypes[i].propertyFlags & want) == want) {
			return i;
		}
	}
	DIE("no host visible Vulkan memory type");
}

static void
barrier(VkCommandBuffer cmd, VkImage image, VkImageLayout from, VkImageLayout to)
{
	VkImageMemoryBarrier b = {
	    .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
	    .srcAccessMask = from == VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL ? VK_ACCESS_TRANSFER_WRITE_BIT : 0,
	    .dstAccessMask = to == VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL ? VK_ACCESS_TRANSFER_WRITE_BIT
	                                                                : VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT,
	    .oldLayout = from,
	    .newLayout = to,
	    .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
	    .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
	    .image = image,
	    .subresourceRange = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1},
	};
	vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, 0, 0, NULL, 0,
	                     NULL, 1, &b);
}

static void
staging_destroy(struct staging *st)
{
	if (g.view) {
		free(st->map);
	} else if (st->buffer != VK_NULL_HANDLE) {
		vkUnmapMemory(g.vk.device, st->memory);
		vkDestroyBuffer(g.vk.device, st->buffer, NULL);
		vkFreeMemory(g.vk.device, st->memory, NULL);
	}
	*st = (struct staging){0};
}

static void
staging_create(struct staging *st, size_t size)
{
	if (g.view) {
		st->map = malloc(size);
		st->size = size;
		if (!st->map) {
			DIE("no memory for a picture of %zu bytes", size);
		}
		return;
	}
	VkBufferCreateInfo bi = {.sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
	                         .size = size,
	                         .usage = VK_BUFFER_USAGE_TRANSFER_SRC_BIT,
	                         .sharingMode = VK_SHARING_MODE_EXCLUSIVE};
	vk_must(vkCreateBuffer(g.vk.device, &bi, NULL, &st->buffer), "vkCreateBuffer");
	VkMemoryRequirements req;
	vkGetBufferMemoryRequirements(g.vk.device, st->buffer, &req);
	VkMemoryAllocateInfo ai = {.sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
	                           .allocationSize = req.size,
	                           .memoryTypeIndex =
	                               find_memory_type(g.vk.phys, req.memoryTypeBits,
	                                                VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT)};
	vk_must(vkAllocateMemory(g.vk.device, &ai, NULL, &st->memory), "vkAllocateMemory");
	vk_must(vkBindBufferMemory(g.vk.device, st->buffer, st->memory, 0), "vkBindBufferMemory");
	void *map = NULL;
	vk_must(vkMapMemory(g.vk.device, st->memory, 0, size, 0, &map), "vkMapMemory");
	st->map = map;
	st->size = size;
}

static XrResult
swapchain_create(uint32_t width, uint32_t height, bool once, XrSwapchain *swapchain) // once: written only once, with a single image
{
	if (g.view) {
		return vw_chain_make(width, height, swapchain);
	}
	XrSwapchainCreateInfo sw = {.type = XR_TYPE_SWAPCHAIN_CREATE_INFO,
	                            .createFlags = once ? XR_SWAPCHAIN_CREATE_STATIC_IMAGE_BIT : 0,
	                            .usageFlags = XR_SWAPCHAIN_USAGE_COLOR_ATTACHMENT_BIT |
	                                          XR_SWAPCHAIN_USAGE_TRANSFER_DST_BIT | XR_SWAPCHAIN_USAGE_SAMPLED_BIT,
	                            .format = g.format,
	                            .sampleCount = 1,
	                            .width = width,
	                            .height = height,
	                            .faceCount = 1,
	                            .arraySize = 1,
	                            .mipCount = 1};
	return xrCreateSwapchain(g.session, &sw, swapchain);
}

static void
swapchain_destroy(XrSwapchain swapchain)
{
	if (g.view) {
		vw_chain_free(swapchain);
	} else {
		xrDestroySwapchain(swapchain);
	}
}

// The images of a swapchain; returns how many there are.
static uint32_t
swapchain_images(XrSwapchain swapchain, VkImage images[MAX_IMAGES])
{
	if (g.view) {
		return 1;
	}
	uint32_t count = 0;
	XrSwapchainImageVulkan2KHR imgs[MAX_IMAGES];
	for (int k = 0; k < MAX_IMAGES; k++) {
		imgs[k] = (XrSwapchainImageVulkan2KHR){.type = XR_TYPE_SWAPCHAIN_IMAGE_VULKAN2_KHR};
	}
	XR_MUST(xrEnumerateSwapchainImages(swapchain, MAX_IMAGES, &count, (XrSwapchainImageBaseHeader *)imgs),
	        "xrEnumerateSwapchainImages");
	for (uint32_t k = 0; k < count; k++) {
		images[k] = imgs[k].image;
	}
	return count;
}

// The index of the image to write next.
static uint32_t
swapchain_acquire(XrSwapchain swapchain)
{
	uint32_t idx = 0;
	if (g.view) {
		return 0;
	}
	XR_MUST(xrAcquireSwapchainImage(swapchain, NULL, &idx), "xrAcquireSwapchainImage");
	XrSwapchainImageWaitInfo wi = {.type = XR_TYPE_SWAPCHAIN_IMAGE_WAIT_INFO, .timeout = XR_INFINITE_DURATION};
	XR_MUST(xrWaitSwapchainImage(swapchain, &wi), "xrWaitSwapchainImage");
	return idx;
}

static void
swapchain_release(XrSwapchain swapchain)
{
	XR_MUST(xrReleaseSwapchainImage(swapchain, NULL), "xrReleaseSwapchainImage");
}

// Copies from the staging memory into an image that was acquired.
static void
swapchain_copy(VkImage image, const struct staging *st, const VkBufferImageCopy *region)
{
	struct vk *vk = &g.vk;
	vk_must(vkResetCommandBuffer(vk->cmd, 0), "vkResetCommandBuffer");
	VkCommandBufferBeginInfo bi = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
	                               .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT};
	vk_must(vkBeginCommandBuffer(vk->cmd, &bi), "vkBeginCommandBuffer");
	// XR_KHR_vulkan_enable2: the image is in COLOR_ATTACHMENT_OPTIMAL when acquired and must be
	// back in it when released.
	barrier(vk->cmd, image, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL);
	vkCmdCopyBufferToImage(vk->cmd, st->buffer, image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, region);
	barrier(vk->cmd, image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL);
	vk_must(vkEndCommandBuffer(vk->cmd), "vkEndCommandBuffer");
	VkSubmitInfo si = {.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &vk->cmd};
	vk_must(vkQueueSubmit(vk->queue, 1, &si, VK_NULL_HANDLE), "vkQueueSubmit");
	vk_must(vkQueueWaitIdle(vk->queue), "vkQueueWaitIdle");
}

// The same, and releases it.
static void
swapchain_write(XrSwapchain swapchain, VkImage image, const struct staging *st, const VkBufferImageCopy *region)
{
	if (g.view) {
		vw_chain_write(swapchain, st, region);
		return;
	}
	swapchain_copy(image, st, region);
	swapchain_release(swapchain);
}

static void
window_xr_destroy(struct window *w)
{
	if (w->swapchain != XR_NULL_HANDLE) {
		swapchain_destroy(w->swapchain);
		w->swapchain = XR_NULL_HANDLE;
	}
	staging_destroy(&w->staging);
	w->sc_w = w->sc_h = 0;
	w->cap_w = w->cap_h = 0;
	w->has_image = false;
}

// Create the swapchain of a window, large enough for a width x height picture plus one pixel
// of border on the right and at the bottom.
static void
window_xr_create(struct window *w, uint32_t width, uint32_t height)
{
	window_xr_destroy(w);
	width = width + 1 > SC_MIN_W ? width + 1 : SC_MIN_W;
	height = height + 1 > SC_MIN_H ? height + 1 : SC_MIN_H;
	XR_MUST(swapchain_create(width, height, false, &w->swapchain), "xrCreateSwapchain");
	w->image_count = swapchain_images(w->swapchain, w->images);
	staging_create(&w->staging, (size_t)width * height * 4);
	w->cap_w = width;
	w->cap_h = height;
	logmsg("window %s: swapchain %ux%u, %u images", w->id, width, height, w->image_count);
}

// Put the last capture into the next swapchain image.
static void
window_upload(struct window *w)
{
	if (w->swapchain == XR_NULL_HANDLE || w->pix_w + 1 > w->cap_w || w->pix_h + 1 > w->cap_h) {
		window_xr_create(w, w->pix_w, w->pix_h);
	}
	w->sc_w = w->pix_w;
	w->sc_h = w->pix_h;
	// The picture goes into the top left corner. One more column and one more row repeat the last
	// ones, so that filtering at the right and bottom edge of the shown rectangle does not pick
	// up whatever is next to it in the image.
	const uint32_t uw = w->pix_w + 1, uh = w->pix_h + 1;
	for (uint32_t y = 0; y < uh; y++) {
		const uint8_t *s = w->pixels + (size_t)(y < w->pix_h ? y : w->pix_h - 1) * w->pix_w * 4;
		uint8_t *d = w->staging.map + (size_t)y * uw * 4;
		if (g.format_bgra) {
			memcpy(d, s, (size_t)w->pix_w * 4);
		} else {
			for (uint32_t x = 0; x < w->pix_w; x++) {
				d[x * 4 + 0] = s[x * 4 + 2];
				d[x * 4 + 1] = s[x * 4 + 1];
				d[x * 4 + 2] = s[x * 4 + 0];
				d[x * 4 + 3] = 255;
			}
		}
		memcpy(d + (size_t)w->pix_w * 4, d + (size_t)(w->pix_w - 1) * 4, 4);
	}
	VkBufferImageCopy region = {.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1}, .imageExtent = {uw, uh, 1}};
	uint32_t idx = swapchain_acquire(w->swapchain);
	swapchain_write(w->swapchain, w->images[idx], &w->staging, &region);
	w->has_image = true;
	w->dirty = false;
	w->uploads++;
}

// Create the instance, the Vulkan device and the session. Returns false if the runtime is not
// reachable yet (the caller tries again later); failures after that are fatal.
static bool
xr_init(void)
{
	const char *exts[8] = {XR_KHR_VULKAN_ENABLE2_EXTENSION_NAME};
	uint32_t ext_count = 1 + sp_extensions(exts + 1, 7);
	XrInstanceCreateInfo ici = {.type = XR_TYPE_INSTANCE_CREATE_INFO,
	                            .applicationInfo = {.applicationName = "psl-spaced",
	                                                .applicationVersion = 1,
	                                                .apiVersion = XR_MAKE_VERSION(1, 0, 0)},
	                            .enabledExtensionCount = ext_count,
	                            .enabledExtensionNames = exts};
	XrResult r = xrCreateInstance(&ici, &g.instance);
	if (XR_FAILED(r)) {
		g.instance = XR_NULL_HANDLE;
		logmsg("xrCreateInstance failed (%d): the OpenXR runtime is not reachable, trying again", (int)r);
		return false;
	}
	XrInstanceProperties ip = {.type = XR_TYPE_INSTANCE_PROPERTIES};
	XR_MUST(xrGetInstanceProperties(g.instance, &ip), "xrGetInstanceProperties");
	snprintf(g.runtime_name, sizeof(g.runtime_name), "%s", ip.runtimeName);

	XrSystemGetInfo sgi = {.type = XR_TYPE_SYSTEM_GET_INFO, .formFactor = XR_FORM_FACTOR_HEAD_MOUNTED_DISPLAY};
	XR_MUST(xrGetSystem(g.instance, &sgi, &g.system), "xrGetSystem");
	XrSystemProperties sp = {.type = XR_TYPE_SYSTEM_PROPERTIES};
	XR_MUST(xrGetSystemProperties(g.instance, g.system, &sp), "xrGetSystemProperties");
	snprintf(g.system_name, sizeof(g.system_name), "%s", sp.systemName);
	XrViewConfigurationView vcv[NVIEWS] = {{.type = XR_TYPE_VIEW_CONFIGURATION_VIEW},
	                                       {.type = XR_TYPE_VIEW_CONFIGURATION_VIEW}};
	uint32_t n = 0;
	XR_MUST(xrEnumerateViewConfigurationViews(g.instance, g.system, XR_VIEW_CONFIGURATION_TYPE_PRIMARY_STEREO, NVIEWS, &n,
	                                          vcv),
	        "xrEnumerateViewConfigurationViews");
	for (uint32_t i = 0; i < NVIEWS && i < n; i++) {
		g.view_w[i] = vcv[i].recommendedImageRectWidth;
		g.view_h[i] = vcv[i].recommendedImageRectHeight;
	}

	// Environment blend mode: the runtime's first choice among the two this program can do, unless
	// PSL_SPACED_BLEND names one. Nothing but the mode differs: the windows are opaque either way
	// (their layers do not carry XR_COMPOSITION_LAYER_BLEND_TEXTURE_SOURCE_ALPHA_BIT), and where
	// no window is, nothing is submitted.
	XrEnvironmentBlendMode modes[8];
	uint32_t mode_count = 0;
	XR_MUST(xrEnumerateEnvironmentBlendModes(g.instance, g.system, XR_VIEW_CONFIGURATION_TYPE_PRIMARY_STEREO, 8, &mode_count,
	                                         modes),
	        "xrEnumerateEnvironmentBlendModes");
	const char *want_blend = getenv("PSL_SPACED_BLEND");
	bool has_alpha = false, has_opaque = false;
	g.blend_mode = 0;
	g.blend_modes[0] = 0;
	for (uint32_t i = 0; i < mode_count; i++) {
		const char *name = modes[i] == XR_ENVIRONMENT_BLEND_MODE_ALPHA_BLEND ? "alpha"
		                   : modes[i] == XR_ENVIRONMENT_BLEND_MODE_OPAQUE    ? "opaque"
		                   : modes[i] == XR_ENVIRONMENT_BLEND_MODE_ADDITIVE  ? "additive"
		                                                                     : "other";
		size_t len = strlen(g.blend_modes);
		snprintf(g.blend_modes + len, sizeof(g.blend_modes) - len, "%s%s", i ? "," : "", name);
		has_alpha = has_alpha || modes[i] == XR_ENVIRONMENT_BLEND_MODE_ALPHA_BLEND;
		has_opaque = has_opaque || modes[i] == XR_ENVIRONMENT_BLEND_MODE_OPAQUE;
		if (g.blend_mode == 0 &&
		    (modes[i] == XR_ENVIRONMENT_BLEND_MODE_ALPHA_BLEND || modes[i] == XR_ENVIRONMENT_BLEND_MODE_OPAQUE)) {
			g.blend_mode = modes[i];
		}
	}
	if (want_blend && !strcmp(want_blend, "opaque") && has_opaque) {
		g.blend_mode = XR_ENVIRONMENT_BLEND_MODE_OPAQUE;
	} else if (want_blend && !strcmp(want_blend, "alpha") && has_alpha) {
		g.blend_mode = XR_ENVIRONMENT_BLEND_MODE_ALPHA_BLEND;
	} else if (want_blend && want_blend[0] && strcmp(want_blend, "auto")) {
		logmsg("PSL_SPACED_BLEND=%s: not offered by the runtime (%s) or not a mode this program knows; using the runtime's choice",
		       want_blend, g.blend_modes);
	}
	if (g.blend_mode == 0) {
		DIE("the runtime offers neither the opaque nor the alpha blend environment blend mode (%s)", g.blend_modes);
	}
	logmsg("environment blend modes of the runtime: %s; using %s", g.blend_modes,
	       g.blend_mode == XR_ENVIRONMENT_BLEND_MODE_ALPHA_BLEND ? "alpha" : "opaque");

	XrGraphicsRequirementsVulkan2KHR greq = {.type = XR_TYPE_GRAPHICS_REQUIREMENTS_VULKAN2_KHR};
	PFN_xrGetVulkanGraphicsRequirements2KHR get_req = NULL;
	PFN_xrCreateVulkanInstanceKHR create_vk_instance = NULL;
	PFN_xrGetVulkanGraphicsDevice2KHR get_vk_device = NULL;
	PFN_xrCreateVulkanDeviceKHR create_vk_device = NULL;
	XR_MUST(xrGetInstanceProcAddr(g.instance, "xrGetVulkanGraphicsRequirements2KHR", (PFN_xrVoidFunction *)&get_req),
	        "xrGetInstanceProcAddr");
	XR_MUST(xrGetInstanceProcAddr(g.instance, "xrCreateVulkanInstanceKHR", (PFN_xrVoidFunction *)&create_vk_instance),
	        "xrGetInstanceProcAddr");
	XR_MUST(xrGetInstanceProcAddr(g.instance, "xrGetVulkanGraphicsDevice2KHR", (PFN_xrVoidFunction *)&get_vk_device),
	        "xrGetInstanceProcAddr");
	XR_MUST(xrGetInstanceProcAddr(g.instance, "xrCreateVulkanDeviceKHR", (PFN_xrVoidFunction *)&create_vk_device),
	        "xrGetInstanceProcAddr");
	XR_MUST(get_req(g.instance, g.system, &greq), "xrGetVulkanGraphicsRequirements2KHR");

	struct vk *vk = &g.vk;
	VkResult vr = VK_SUCCESS;
	VkApplicationInfo app_info = {.sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
	                              .pApplicationName = "psl-spaced",
	                              .apiVersion = VK_API_VERSION_1_1};
	VkInstanceCreateInfo vici = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pApplicationInfo = &app_info};
	XrVulkanInstanceCreateInfoKHR xvici = {.type = XR_TYPE_VULKAN_INSTANCE_CREATE_INFO_KHR,
	                                       .systemId = g.system,
	                                       .pfnGetInstanceProcAddr = vkGetInstanceProcAddr,
	                                       .vulkanCreateInfo = &vici};
	XR_MUST(create_vk_instance(g.instance, &xvici, &vk->instance, &vr), "xrCreateVulkanInstanceKHR");
	vk_must(vr, "vkCreateInstance (through the runtime)");
	XrVulkanGraphicsDeviceGetInfoKHR gdi = {.type = XR_TYPE_VULKAN_GRAPHICS_DEVICE_GET_INFO_KHR,
	                                        .systemId = g.system,
	                                        .vulkanInstance = vk->instance};
	XR_MUST(get_vk_device(g.instance, &gdi, &vk->phys), "xrGetVulkanGraphicsDevice2KHR");
	VkPhysicalDeviceProperties pdp;
	vkGetPhysicalDeviceProperties(vk->phys, &pdp);
	vk->cpu = pdp.deviceType == VK_PHYSICAL_DEVICE_TYPE_CPU;
	uint32_t qn = 0;
	vkGetPhysicalDeviceQueueFamilyProperties(vk->phys, &qn, NULL);
	VkQueueFamilyProperties qf[32];
	if (qn > 32) {
		qn = 32;
	}
	vkGetPhysicalDeviceQueueFamilyProperties(vk->phys, &qn, qf);
	vk->queue_family = UINT32_MAX;
	for (uint32_t i = 0; i < qn; i++) {
		if (qf[i].queueFlags & VK_QUEUE_GRAPHICS_BIT) {
			vk->queue_family = i;
			break;
		}
	}
	if (vk->queue_family == UINT32_MAX) {
		DIE("no graphics queue family");
	}
	float prio = 1.0f;
	VkDeviceQueueCreateInfo qci = {.sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
	                               .queueFamilyIndex = vk->queue_family,
	                               .queueCount = 1,
	                               .pQueuePriorities = &prio};
	VkDeviceCreateInfo dci = {.sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
	                          .queueCreateInfoCount = 1,
	                          .pQueueCreateInfos = &qci};
	XrVulkanDeviceCreateInfoKHR xdci = {.type = XR_TYPE_VULKAN_DEVICE_CREATE_INFO_KHR,
	                                    .systemId = g.system,
	                                    .pfnGetInstanceProcAddr = vkGetInstanceProcAddr,
	                                    .vulkanPhysicalDevice = vk->phys,
	                                    .vulkanCreateInfo = &dci};
	XR_MUST(create_vk_device(g.instance, &xdci, &vk->device, &vr), "xrCreateVulkanDeviceKHR");
	vk_must(vr, "vkCreateDevice (through the runtime)");
	vkGetDeviceQueue(vk->device, vk->queue_family, 0, &vk->queue);
	VkCommandPoolCreateInfo cpi = {.sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
	                               .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT,
	                               .queueFamilyIndex = vk->queue_family};
	vk_must(vkCreateCommandPool(vk->device, &cpi, NULL, &vk->pool), "vkCreateCommandPool");
	VkCommandBufferAllocateInfo cai = {.sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
	                                   .commandPool = vk->pool,
	                                   .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY,
	                                   .commandBufferCount = 1};
	vk_must(vkAllocateCommandBuffers(vk->device, &cai, &vk->cmd), "vkAllocateCommandBuffers");

	XrGraphicsBindingVulkan2KHR binding = {.type = XR_TYPE_GRAPHICS_BINDING_VULKAN2_KHR,
	                                       .instance = vk->instance,
	                                       .physicalDevice = vk->phys,
	                                       .device = vk->device,
	                                       .queueFamilyIndex = vk->queue_family,
	                                       .queueIndex = 0};
	XrSessionCreateInfo sci = {.type = XR_TYPE_SESSION_CREATE_INFO, .next = &binding, .systemId = g.system};
	XR_MUST(xrCreateSession(g.instance, &sci, &g.session), "xrCreateSession");

	int64_t formats[64];
	uint32_t fn = 0;
	XR_MUST(xrEnumerateSwapchainFormats(g.session, 64, &fn, formats), "xrEnumerateSwapchainFormats");
	// sRGB formats: the window pixels are sRGB encoded; the runtime linearises them when sampling
	// and encodes them again for the display. BGRA first: that is the byte order of the captures.
	static const int64_t wanted[] = {VK_FORMAT_B8G8R8A8_SRGB, VK_FORMAT_R8G8B8A8_SRGB, VK_FORMAT_B8G8R8A8_UNORM,
	                                 VK_FORMAT_R8G8B8A8_UNORM};
	g.format = 0;
	for (size_t k = 0; k < sizeof(wanted) / sizeof(wanted[0]) && g.format == 0; k++) {
		for (uint32_t i = 0; i < fn; i++) {
			if (formats[i] == wanted[k]) {
				g.format = wanted[k];
				break;
			}
		}
	}
	if (g.format == 0) {
		DIE("the runtime offers no 8 bit RGBA/BGRA swapchain format");
	}
	g.format_bgra = g.format == VK_FORMAT_B8G8R8A8_SRGB || g.format == VK_FORMAT_B8G8R8A8_UNORM;

	XrReferenceSpaceCreateInfo rsci = {.type = XR_TYPE_REFERENCE_SPACE_CREATE_INFO,
	                                   .referenceSpaceType = XR_REFERENCE_SPACE_TYPE_VIEW,
	                                   .poseInReferenceSpace = {.orientation = {0, 0, 0, 1}}};
	XR_MUST(xrCreateReferenceSpace(g.session, &rsci, &g.view_space), "xrCreateReferenceSpace(VIEW)");
	// The room frame is the STAGE space. A runtime without STAGE gets LOCAL instead (the origin
	// is then where the headset started, not a point on the floor); the status says which.
	rsci.referenceSpaceType = XR_REFERENCE_SPACE_TYPE_STAGE;
	g.room_space_name = "stage";
	if (XR_FAILED(xrCreateReferenceSpace(g.session, &rsci, &g.stage_space))) {
		rsci.referenceSpaceType = XR_REFERENCE_SPACE_TYPE_LOCAL;
		g.room_space_name = "local";
		XR_MUST(xrCreateReferenceSpace(g.session, &rsci, &g.stage_space), "xrCreateReferenceSpace(LOCAL)");
	}
	logmsg("runtime %s %u.%u.%u, system \"%s\", views %ux%u + %ux%u, format %lld, vulkan device \"%s\", room space %s",
	       ip.runtimeName, XR_VERSION_MAJOR(ip.runtimeVersion), XR_VERSION_MINOR(ip.runtimeVersion),
	       XR_VERSION_PATCH(ip.runtimeVersion), sp.systemName, g.view_w[0], g.view_h[0], g.view_w[1], g.view_h[1],
	       (long long)g.format, pdp.deviceName, g.room_space_name);
	g.xr_ready = true;
	sp_input_setup();
	sp_clock_open();
	if (g.shell) {
		sh_xr_ready();
		return true;
	}
	// The swapchains of all windows of the layout, now, while the runtime has nothing to draw.
	for (int i = 0; i < MAX_WINDOWS; i++) {
		if (g.windows[i].used) {
			window_xr_create(&g.windows[i], (uint32_t)g.windows[i].want_w, (uint32_t)g.windows[i].want_h);
		}
	}
	return true;
}

static void
xr_poll_events(void)
{
	XrEventDataBuffer ev = {.type = XR_TYPE_EVENT_DATA_BUFFER};
	while (xrPollEvent(g.instance, &ev) == XR_SUCCESS) {
		if (ev.type == XR_TYPE_EVENT_DATA_SESSION_STATE_CHANGED) {
			XrEventDataSessionStateChanged *sc = (XrEventDataSessionStateChanged *)&ev;
			logmsg("session state %d", (int)sc->state);
			sp_session_state(sc->state);
			if (sc->state == XR_SESSION_STATE_READY) {
				XrSessionBeginInfo sbi = {.type = XR_TYPE_SESSION_BEGIN_INFO,
				                          .primaryViewConfigurationType = XR_VIEW_CONFIGURATION_TYPE_PRIMARY_STEREO};
				XR_MUST(xrBeginSession(g.session, &sbi), "xrBeginSession");
				g.session_running = true;
			} else if (sc->state == XR_SESSION_STATE_STOPPING) {
				XR_MUST(xrEndSession(g.session), "xrEndSession");
				g.session_running = false;
			} else if (sc->state == XR_SESSION_STATE_EXITING || sc->state == XR_SESSION_STATE_LOSS_PENDING) {
				g.exit_requested = true;
			}
		} else if (ev.type == XR_TYPE_EVENT_DATA_INSTANCE_LOSS_PENDING) {
			g.exit_requested = true;
		}
		ev = (XrEventDataBuffer){.type = XR_TYPE_EVENT_DATA_BUFFER};
	}
}

static void
frame_log_write(XrTime display_time, int64_t locate_ns, const XrCompositionLayerQuad *quads, struct window *const *shown,
                uint32_t count)
{
	if (!g.frame_log) {
		return;
	}
	FILE *f = g.frame_log;
	// mono_ns: CLOCK_MONOTONIC when the head pose was queried; end_ns: after xrEndFrame returned.
	fprintf(f, "{\"frame\":%lu,\"mono_ns\":%lld,\"end_ns\":%lld,\"display_time\":%lld,\"room_space\":\"%s\",\"blend\":\"%s\"",
	        g.frames, (long long)locate_ns, (long long)ts_ns(now_mono()), (long long)display_time, g.room_space_name,
	        g.blend_mode == XR_ENVIRONMENT_BLEND_MODE_ALPHA_BLEND ? "alpha" : "opaque");
	sp_frame_log(f);
	fprintf(f, ",\"head\":{\"valid\":%s,\"pos\":[%.6f,%.6f,%.6f],\"ori\":[%.6f,%.6f,%.6f,%.6f]}",
	        g.head_valid ? "true" : "false", g.head.position.x, g.head.position.y, g.head.position.z,
	        g.head.orientation.x, g.head.orientation.y, g.head.orientation.z, g.head.orientation.w);
	fprintf(f, ",\"views\":[");
	for (int i = 0; i < NVIEWS; i++) {
		const XrView *v = &g.views[i];
		fprintf(f, "%s{\"pos\":[%.6f,%.6f,%.6f],\"ori\":[%.6f,%.6f,%.6f,%.6f],\"fov\":[%.6f,%.6f,%.6f,%.6f],\"size\":[%u,%u]}",
		        i ? "," : "", v->pose.position.x, v->pose.position.y, v->pose.position.z, v->pose.orientation.x,
		        v->pose.orientation.y, v->pose.orientation.z, v->pose.orientation.w, v->fov.angleLeft,
		        v->fov.angleRight, v->fov.angleUp, v->fov.angleDown, g.view_w[i], g.view_h[i]);
	}
	fprintf(f, "],\"windows\":[");
	for (uint32_t i = 0; i < count; i++) {
		const struct window *w = shown[i];
		const XrCompositionLayerQuad *q = &quads[i];
		fprintf(f,
		        "%s{\"id\":\"%s\",\"output\":\"%s\",\"anchor\":\"%s\",\"pinned\":%s,\"pos\":[%.6f,%.6f,%.6f],"
		        "\"ori\":[%.6f,%.6f,%.6f,%.6f],\"size_m\":[%.6f,%.6f],\"pixels\":[%u,%u],\"uploads\":%lu}",
		        i ? "," : "", w->id, w->output_name, w->anchor == ANCHOR_HEAD ? "head" : "room",
		        w->pinned ? "true" : "false", q->pose.position.x, q->pose.position.y, q->pose.position.z,
		        q->pose.orientation.x, q->pose.orientation.y, q->pose.orientation.z, q->pose.orientation.w,
		        q->size.width, q->size.height, w->sc_w, w->sc_h, w->uploads);
	}
	fprintf(f, "]}\n");
	fflush(f);
}

// The head pose in the room frame and the views in the head frame, for the frame that is being made.
static void
locate_head(XrTime time)
{
	XrSpaceLocation loc = {.type = XR_TYPE_SPACE_LOCATION};
	const XrSpaceLocationFlags need = XR_SPACE_LOCATION_POSITION_VALID_BIT | XR_SPACE_LOCATION_ORIENTATION_VALID_BIT;
	g.head_valid = XR_SUCCEEDED(xrLocateSpace(g.view_space, g.stage_space, time, &loc)) && (loc.locationFlags & need) == need;
	if (g.head_valid) {
		g.head = loc.pose;
	}
	XrViewState vs = {.type = XR_TYPE_VIEW_STATE};
	XrViewLocateInfo vli = {.type = XR_TYPE_VIEW_LOCATE_INFO,
	                        .viewConfigurationType = XR_VIEW_CONFIGURATION_TYPE_PRIMARY_STEREO,
	                        .displayTime = time,
	                        .space = g.view_space};
	XrView views[NVIEWS] = {{.type = XR_TYPE_VIEW}, {.type = XR_TYPE_VIEW}};
	uint32_t vn = 0;
	if (XR_SUCCEEDED(xrLocateViews(g.session, &vli, &vs, NVIEWS, &vn, views)) && vn == NVIEWS) {
		memcpy(g.views, views, sizeof(views));
		g.views_valid = true;
	}
}

// Hands the layers to the runtime.
static void
frame_end(XrTime time, const XrCompositionLayerBaseHeader *const *layers, uint32_t count)
{
	XrFrameEndInfo fei = {.type = XR_TYPE_FRAME_END_INFO,
	                      .displayTime = time,
	                      .environmentBlendMode = g.blend_mode,
	                      .layerCount = count,
	                      .layers = layers};
	XR_MUST(xrEndFrame(g.session, &fei), "xrEndFrame");
	g.frames++;
}

static void
xr_frame(void)
{
	XrFrameState fs = {.type = XR_TYPE_FRAME_STATE};
	XR_MUST(xrWaitFrame(g.session, NULL, &fs), "xrWaitFrame");
	XR_MUST(xrBeginFrame(g.session, NULL), "xrBeginFrame");

	static XrCompositionLayerQuad quads[MAX_WINDOWS];
	static struct window *shown[MAX_WINDOWS];
	const XrCompositionLayerBaseHeader *layers[MAX_WINDOWS];
	uint32_t count = 0;
	sp_frame_begin(fs.shouldRender); // replay: this frame of the recording, before any pose is read
	int64_t locate_ns = ts_ns(now_mono());

	if (fs.shouldRender) {
		locate_head(fs.predictedDisplayTime);
		for (int i = 0; i < MAX_WINDOWS; i++) {
			struct window *w = &g.windows[i];
			if (w->used && !w->hidden && w->pixels && (w->builtin || w->output_name[0]) &&
			    (w->dirty || w->sc_w != w->pix_w || w->sc_h != w->pix_h)) {
				window_upload(w);
			}
		}
		sp_frame_input(fs.predictedDisplayTime); // may move windows
		// Application windows first, on top of them the panels: the one drawn by this program (the
		// keyboard) and the notifications.
		for (int pass = 0; pass < 2; pass++) {
			for (int i = 0; i < MAX_WINDOWS; i++) {
				struct window *w = &g.windows[i];
				XrPosef pose;
				bool view_space = false;
				if (!w->used || w->hidden || (w->builtin || window_is_note(w)) != (pass == 1) || !w->has_image ||
				    (!w->builtin && !w->output_name[0]) ||
				    !sp_layer_pose(w, &pose, &view_space)) {
					continue;
				}
				double height_m = w->width_m * (double)w->sc_h / (double)w->sc_w;
				quads[count] = (XrCompositionLayerQuad){
				    .type = XR_TYPE_COMPOSITION_LAYER_QUAD,
				    .space = view_space ? g.view_space : g.stage_space,
				    .eyeVisibility = XR_EYE_VISIBILITY_BOTH,
				    .subImage = {.swapchain = w->swapchain, .imageRect = {{0, 0}, {(int32_t)w->sc_w, (int32_t)w->sc_h}}},
				    .pose = pose,
				    .size = {(float)w->width_m, (float)height_m},
				};
				shown[count] = w;
				layers[count] = (const XrCompositionLayerBaseHeader *)&quads[count];
				count++;
			}
		}
	}

	frame_end(fs.predictedDisplayTime, layers, count);
	if (g.frames == 1 || (g.frames % 64) == 0) {
		logmsg("frame %lu submitted, %u windows", g.frames, count);
	}
	frame_log_write(fs.predictedDisplayTime, locate_ns, quads, shown, count);
}

/*
 * Control socket.
 */

struct reply
{
	char buf[1 << 19]; // "nodes" of a full table is the longest
	size_t len;
};

static void
rprintf(struct reply *r, const char *fmt, ...)
{
	va_list ap;
	va_start(ap, fmt);
	int n = vsnprintf(r->buf + r->len, sizeof(r->buf) - r->len, fmt, ap);
	va_end(ap);
	if (n > 0) {
		r->len += (size_t)n < sizeof(r->buf) - r->len ? (size_t)n : sizeof(r->buf) - r->len - 1;
	}
}

static bool
parse_double(const char *s, double *out)
{
	char *end = NULL;
	errno = 0;
	double v = strtod(s, &end);
	if (errno || end == s || *end || !isfinite(v)) {
		return false;
	}
	*out = v;
	return true;
}

static void
changed(struct reply *r, const struct window *w)
{
	char line[512];
	layout_save();
	window_format(w, line, sizeof(line));
	rprintf(r, "OK %s\n", line);
	logmsg("layout: %s", line);
	sp_event_window_changed(w);
}

// The pose of the headset frame in the room frame, as doubles. false: not known (yet).
static bool
head_pose(double pos[3], double ori[4])
{
	if (!g.head_valid) {
		return false;
	}
	pos[0] = g.head.position.x;
	pos[1] = g.head.position.y;
	pos[2] = g.head.position.z;
	ori[0] = g.head.orientation.x;
	ori[1] = g.head.orientation.y;
	ori[2] = g.head.orientation.z;
	ori[3] = g.head.orientation.w;
	return true;
}

#include "space.h"

#include "shell.h"

#include "view.h"

/*
 * Commands (arguments separated by blanks, one command per connection). The reply is one or
 * more lines; the first starts with "OK" or "ERR".
 *
 *   status                      runtime, session, frame count, layout source, head pose, CLOCK_MONOTONIC
 *   list                        one "window ..." line per window, plus output= and capture state
 *   attach ID OUTPUT            show the output OUTPUT as window ID (created if it is new)
 *   detach ID                   stop showing window ID (its layout entry stays)
 *   forget ID                   detach and remove the layout entry
 *   get ID pixels               "OK W H": the pixel size the layout wants for the window
 *   setpixels ID W H            record a new pixel size (the session applies it to the output)
 *   move ID X Y Z               set the position (metres, in the window's anchor frame)
 *   moveby ID DX DY DZ          move by an offset along the axes of the anchor frame
 *   slide ID DX DY DZ           move by an offset along the window's own axes (right, up, towards the viewer)
 *   orient ID YAW PITCH         set the orientation: yaw about +Y, then pitch about +X (degrees)
 *   turnby ID DYAW              rotate about the +Y axis through the window centre (degrees)
 *   face ID                     turn the window (yaw only) so that it faces the headset
 *   width ID METRES             set the width in space; the height follows the pixel aspect
 *   scale ID FACTOR             multiply the width
 *   anchor ID room|head|plane:P change the anchor frame, keeping the window where it is now
 *   (more in space.h: simclock, vkbd, planes, snap; shell.h and view.h have their own lists)
 *   pin ID 0|1|toggle           a pinned window refuses every change of pose, size and anchor
 *   save                        write the layout file now
 *   quit                        save and exit
 */
static void
handle_command(char *line, struct reply *r)
{
	if ((g.view && vw_command(line, r)) || (g.shell && sh_command(line, r))) {
		return;
	}
	char *argv[8];
	int argc = 0;
	for (char *tok = strtok(line, " \t\r\n"); tok && argc < 8; tok = strtok(NULL, " \t\r\n")) {
		argv[argc++] = tok;
	}
	if (argc == 0) {
		rprintf(r, "ERR empty command\n");
		return;
	}
	const char *cmd = argv[0];
	if (sp_command(argc, argv, r)) {
		return;
	}

	if (!strcmp(cmd, "status") && argc == 1) {
		int attached = 0, total = 0;
		for (int i = 0; i < MAX_WINDOWS; i++) {
			if (g.windows[i].used) {
				total++;
				attached += g.windows[i].output_name[0] != 0;
			}
		}
		rprintf(r, "OK xr=%s session=%s frames=%lu room_space=%s windows=%d attached=%d layout_source=%s\n",
		        g.xr_ready ? "ready" : "waiting", g.session_running ? "running" : "idle", g.frames,
		        g.room_space_name ? g.room_space_name : "none", total, attached, g.layout_source);
		rprintf(r, "layout %s\n", g.layout_note);
		rprintf(r, "clock mono_ns=%lld\n", (long long)ts_ns(now_mono()));
		rprintf(r, "space sim_clock=%s input=%s%s%s focused=%d planes=%d events=%s\n", sp.clock_on ? "on" : "off", sp.have_gaze ? "gaze," : "",
		        sp.have_hands ? "hands," : "", sp.have_ctrl ? "controllers" : "", sp.focused, sp.nplanes, sp.events ? sp.events_path : "-");
		if (g.xr_ready) {
			rprintf(r, "runtime %s\nsystem %s\n", g.runtime_name, g.system_name);
			rprintf(r, "display blend=%s offered=%s\n",
			        g.blend_mode == XR_ENVIRONMENT_BLEND_MODE_ALPHA_BLEND ? "alpha" : "opaque", g.blend_modes);
		}
		if (g.head_valid) {
			rprintf(r, "head pos=%.4f,%.4f,%.4f ori=%.4f,%.4f,%.4f,%.4f\n", g.head.position.x, g.head.position.y,
			        g.head.position.z, g.head.orientation.x, g.head.orientation.y, g.head.orientation.z,
			        g.head.orientation.w);
		}
		if (g.shell) {
			sh_status(r);
		}
		return;
	}
	if (!strcmp(cmd, "list") && argc == 1) {
		rprintf(r, "OK\n");
		for (int i = 0; i < MAX_WINDOWS; i++) {
			const struct window *w = &g.windows[i];
			if (!w->used) {
				continue;
			}
			char line2[512];
			window_format(w, line2, sizeof(line2));
			rprintf(r, "%s output=%s captured=%ux%u captures=%lu uploads=%lu%s%s%s\n", line2,
			        w->output_name[0] ? w->output_name : "-", w->pix_w, w->pix_h, w->captures, w->uploads,
			        w->builtin ? " builtin" : "", window_is_note(w) ? " panel" : "", w->hidden ? " hidden" : "");
		}
		if (g.shell) {
			sh_list(r);
		}
		return;
	}
	if (!strcmp(cmd, "save") && argc == 1) {
		rprintf(r, layout_save() ? "OK saved %s\n" : "ERR cannot write %s\n", g.layout_path);
		return;
	}
	if (!strcmp(cmd, "quit") && argc == 1) {
		layout_save();
		g_stop = 1;
		rprintf(r, "OK\n");
		return;
	}
	if (argc < 2) {
		rprintf(r, "ERR unknown command or missing argument\n");
		return;
	}
	const char *id = argv[1];
	if (!id_ok(id)) {
		rprintf(r, "ERR bad window id\n");
		return;
	}
	struct window *w = window_find(id);

	if (!strcmp(cmd, "attach") && argc == 3) {
		if (strlen(argv[2]) >= sizeof(w->output_name)) {
			rprintf(r, "ERR bad output name\n");
			return;
		}
		// An output shows one window. A stale attachment of another window (left over from an
		// earlier session whose outputs were numbered differently) gives way.
		for (int i = 0; i < MAX_WINDOWS; i++) {
			if (g.windows[i].used && &g.windows[i] != w && !strcmp(g.windows[i].output_name, argv[2])) {
				logmsg("window %s: detached, %s now shows %s", g.windows[i].id, argv[2], id);
				window_detach(&g.windows[i]);
			}
		}
		bool created = false;
		if (!w) {
			w = window_create(id);
			created = true;
			if (!w) {
				rprintf(r, "ERR too many windows\n");
				return;
			}
		}
		if (strcmp(w->output_name, argv[2])) {
			window_detach(w);
			snprintf(w->output_name, sizeof(w->output_name), "%s", argv[2]);
		}
		windows_bind_outputs();
		attach_state_save();
		if (created) {
			layout_save();
			if (g.xr_ready) {
				window_xr_create(w, (uint32_t)w->want_w, (uint32_t)w->want_h);
			}
		}
		rprintf(r, "OK attached %s to %s%s%s\n", w->id, w->output_name, created ? " (new window, placed automatically)" : "",
		        w->out ? "" : " (output not present yet)");
		logmsg("window %s: attached to %s", w->id, w->output_name);
		return;
	}
	if (!w) {
		rprintf(r, "ERR no window %s\n", id);
		return;
	}
	if (!strcmp(cmd, "detach") && argc == 2) {
		sp_window_gone(w);
		window_detach(w);
		w->has_image = false; // shown again only with a fresh picture, not with the one from before
		attach_state_save();
		rprintf(r, "OK detached %s\n", id);
		return;
	}
	if (!strcmp(cmd, "forget") && argc == 2) {
		sp_window_gone(w);
		window_detach(w);
		free(w->pixels);
		if (g.xr_ready) {
			window_xr_destroy(w);
		}
		w->used = false;
		attach_state_save();
		layout_save();
		rprintf(r, "OK forgot %s\n", id);
		return;
	}
	if (!strcmp(cmd, "get") && argc == 3 && !strcmp(argv[2], "pixels")) {
		rprintf(r, "OK %d %d\n", w->want_w, w->want_h);
		return;
	}
	if (!strcmp(cmd, "pin") && argc == 3) {
		if (!strcmp(argv[2], "toggle")) {
			w->pinned = !w->pinned;
		} else if (!strcmp(argv[2], "0") || !strcmp(argv[2], "1")) {
			w->pinned = argv[2][0] == '1';
		} else {
			rprintf(r, "ERR pin takes 0, 1 or toggle\n");
			return;
		}
		changed(r, w);
		return;
	}

	// Everything below changes the pose, size or anchor.
	bool is_change = !strcmp(cmd, "setpixels") || !strcmp(cmd, "move") || !strcmp(cmd, "moveby") || !strcmp(cmd, "slide") ||
	                 !strcmp(cmd, "orient") ||
	                 !strcmp(cmd, "turnby") || !strcmp(cmd, "face") || !strcmp(cmd, "width") || !strcmp(cmd, "scale") ||
	                 !strcmp(cmd, "anchor");
	if (is_change && w->pinned) {
		rprintf(r, "ERR window %s is pinned\n", id);
		return;
	}
	double a[3];
	if (!strcmp(cmd, "setpixels") && argc == 4) {
		int pw = atoi(argv[2]), ph = atoi(argv[3]);
		if (pw < 64 || ph < 64 || pw > 8192 || ph > 8192) {
			rprintf(r, "ERR pixel size out of range (64 to 8192)\n");
			return;
		}
		w->want_w = pw;
		w->want_h = ph;
		changed(r, w);
		return;
	}
	if ((!strcmp(cmd, "move") || !strcmp(cmd, "moveby") || !strcmp(cmd, "slide")) && argc == 5) {
		for (int i = 0; i < 3; i++) {
			if (!parse_double(argv[2 + i], &a[i]) || fabs(a[i]) > 100.0) {
				rprintf(r, "ERR bad coordinate\n");
				return;
			}
		}
		if (!strcmp(cmd, "slide")) {
			double d[3];
			quat_rotate(w->ori, a, d);
			memcpy(a, d, sizeof(d));
		}
		for (int i = 0; i < 3; i++) {
			w->pos[i] = !strcmp(cmd, "move") ? a[i] : w->pos[i] + a[i];
			if (fabs(w->pos[i]) > 100.0) {
				w->pos[i] = w->pos[i] > 0 ? 100.0 : -100.0;
			}
		}
		changed(r, w);
		return;
	}
	if (!strcmp(cmd, "orient") && argc == 4) {
		if (!parse_double(argv[2], &a[0]) || !parse_double(argv[3], &a[1]) || fabs(a[0]) > 360 || fabs(a[1]) > 90) {
			rprintf(r, "ERR bad angle\n");
			return;
		}
		quat_from_yaw_pitch(a[0], a[1], w->ori);
		changed(r, w);
		return;
	}
	if (!strcmp(cmd, "turnby") && argc == 3) {
		if (!parse_double(argv[2], &a[0]) || fabs(a[0]) > 360) {
			rprintf(r, "ERR bad angle\n");
			return;
		}
		double qy[4];
		quat_from_yaw_pitch(a[0], 0, qy);
		quat_mul(qy, w->ori, w->ori);
		quat_normalize(w->ori);
		changed(r, w);
		return;
	}
	if (!strcmp(cmd, "face") && argc == 2) {
		double hp[3] = {0, 0, 0}, ho[4];
		if (w->anchor == ANCHOR_ROOM && !head_pose(hp, ho)) {
			rprintf(r, "ERR the head pose is not known\n");
			return;
		}
		// The window's +Z must point from the window to the head (horizontally).
		double dx = hp[0] - w->pos[0], dz = hp[2] - w->pos[2];
		if (fabs(dx) < 1e-6 && fabs(dz) < 1e-6) {
			rprintf(r, "ERR the window is at the head position\n");
			return;
		}
		quat_from_yaw_pitch(atan2(dx, dz) * 180.0 / M_PI, 0, w->ori);
		changed(r, w);
		return;
	}
	if ((!strcmp(cmd, "width") || !strcmp(cmd, "scale")) && argc == 3) {
		if (!parse_double(argv[2], &a[0]) || a[0] <= 0) {
			rprintf(r, "ERR bad number\n");
			return;
		}
		double nw = !strcmp(cmd, "width") ? a[0] : w->width_m * a[0];
		if (nw < MIN_WIDTH_M || nw > MAX_WIDTH_M) {
			rprintf(r, "ERR width out of range (%.2f to %.2f m)\n", MIN_WIDTH_M, MAX_WIDTH_M);
			return;
		}
		w->width_m = nw;
		changed(r, w);
		return;
	}
	if (!strcmp(cmd, "anchor") && argc == 3) {
		enum anchor to;
		const char *plane = "";
		if (!strcmp(argv[2], "room")) {
			to = ANCHOR_ROOM;
		} else if (!strcmp(argv[2], "head")) {
			to = ANCHOR_HEAD;
		} else if (!strncmp(argv[2], "plane:", 6) && argv[2][6] && strlen(argv[2] + 6) < sizeof(w->plane)) {
			to = ANCHOR_PLANE;
			plane = argv[2] + 6;
		} else {
			rprintf(r, "ERR anchor takes room, head or plane:ID\n");
			return;
		}
		// Keep the window where it is: its pose in the room, expressed in the new anchor frame.
		struct sp_pose room;
		struct window old = *w;
		if (!sp_window_room_pose(w, &room)) {
			rprintf(r, "ERR the present anchor frame is not known (head pose or plane)\n");
			return;
		}
		w->anchor = to;
		snprintf(w->plane, sizeof(w->plane), "%s", plane);
		if (!sp_window_set_room_pose(w, &room)) {
			*w = old;
			rprintf(r, "ERR the new anchor frame is not known (head pose, or no such plane in the room file)\n");
			return;
		}
		changed(r, w);
		return;
	}
	rprintf(r, "ERR unknown command or wrong number of arguments\n");
}

/*
 * A program that has connected says its line at once, as a rule. One that does not is asked again with every frame, for two
 * seconds, and then answered by what it has said: the picture does not wait for it.
 */
#define MAX_CALLERS 8
#define CALLER_NS 2000000000ll
#define CALLER_FIRST_NS 250000000ll
static struct caller
{
	int64_t came; // 0: nobody
	int fd;
	size_t len;
	char line[4096];
} callers[MAX_CALLERS];
static struct caller *last_caller = callers;

// Where the next one goes. NULL: it has to wait. There is no room, or the one before it has only just come and is still
// speaking: a key goes down before it goes up, and two programs say so
static struct caller *
caller_free(void)
{
	if (last_caller->came && ts_ns(now_mono()) - last_caller->came < CALLER_FIRST_NS) {
		return NULL;
	}
	for (int i = 0; i < MAX_CALLERS; i++) {
		if (!callers[i].came) {
			return &callers[i];
		}
	}
	return NULL;
}

static void
caller_read(struct caller *c)
{
	for (bool all = false; !all;) {
		ssize_t n = recv(c->fd, c->line + c->len, sizeof(c->line) - 1 - c->len, MSG_DONTWAIT);
		if (n < 0 && errno == EAGAIN && ts_ns(now_mono()) - c->came < CALLER_NS) {
			return;
		}
		c->len += n > 0 ? (size_t)n : 0;
		all = n <= 0 || c->len == sizeof(c->line) - 1 || memchr(c->line, '\n', c->len);
	}
	c->line[c->len] = 0;
	static struct reply r;
	r.len = 0;
	handle_command(c->line, &r);
	for (size_t off = 0; off < r.len;) {
		ssize_t n = write(c->fd, r.buf + off, r.len - off);
		if (n <= 0) {
			break;
		}
		off += (size_t)n;
	}
	close(c->fd);
	c->came = 0;
}

static void
control_pump(bool more)
{
	for (int i = 0; i < MAX_CALLERS; i++) {
		if (callers[i].came) {
			caller_read(&callers[i]);
		}
	}
	for (struct caller *c; more && (c = caller_free());) {
		int fd = accept4(g.listen_fd, NULL, NULL, SOCK_CLOEXEC);
		if (fd < 0) {
			return;
		}
		struct timeval tv = {2, 0};
		setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));
		c->came = ts_ns(now_mono());
		c->fd = fd;
		c->len = 0;
		last_caller = c;
		caller_read(c);
	}
}

static void
control_open(void)
{
	struct sockaddr_un sa = {.sun_family = AF_UNIX};
	if (strlen(g.socket_path) >= sizeof(sa.sun_path)) {
		DIE("socket path too long");
	}
	mkdir_parents(g.socket_path);
	strcpy(sa.sun_path, g.socket_path);
	unlink(g.socket_path);
	g.listen_fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
	if (g.listen_fd < 0 || bind(g.listen_fd, (struct sockaddr *)&sa, sizeof(sa)) != 0 || listen(g.listen_fd, 8) != 0) {
		DIE("cannot listen on %s: %s", g.socket_path, strerror(errno));
	}
	chmod(g.socket_path, 0600);
}

/*
 * Main loop.
 */

// Handle Wayland events, control connections and the shell; wait at most timeout_ms for something to happen.
static void
pump(int timeout_ms)
{
	while (wl_display_prepare_read(g.display) != 0) {
		wl_display_dispatch_pending(g.display);
	}
	wl_display_flush(g.display);
	struct pollfd fds[4 + MAX_CALLERS] = {{.fd = wl_display_get_fd(g.display), .events = POLLIN},
	                                      {.fd = caller_free() ? g.listen_fd : -1, .events = POLLIN}};
	nfds_t nfds = 2 + sh_poll_fds(fds + 2);
	for (int i = 0; i < MAX_CALLERS; i++) {
		if (callers[i].came) {
			fds[nfds++] = (struct pollfd){.fd = callers[i].fd, .events = POLLIN};
		}
	}
	int n = poll(fds, nfds, timeout_ms);
	if (n > 0 && (fds[0].revents & POLLIN)) {
		wl_display_read_events(g.display);
	} else {
		wl_display_cancel_read(g.display);
	}
	if (n > 0 && (fds[0].revents & (POLLHUP | POLLERR))) {
		DIE("the Wayland compositor closed the connection");
	}
	if (wl_display_dispatch_pending(g.display) < 0) {
		DIE("Wayland protocol error");
	}
	control_pump(n > 0 && (fds[1].revents & POLLIN));
	sh_pump();
	struct timespec now = now_mono();
	for (int i = 0; i < MAX_WINDOWS; i++) {
		struct window *w = &g.windows[i];
		if (w->used && w->want_retry && ts_ns(now) >= ts_ns(w->retry_at)) {
			w->want_retry = false;
			window_request_frame(w);
		}
	}
	wl_display_flush(g.display);
}

static void
default_path(char *out, size_t n, const char *env, const char *fallback_home_rel, const char *leaf)
{
	const char *base = getenv(env);
	if (base && base[0]) {
		snprintf(out, n, "%s/%s", base, leaf);
	} else {
		const char *home = getenv("HOME");
		snprintf(out, n, "%s/%s/%s", home && home[0] ? home : "/tmp", fallback_home_rel, leaf);
	}
}

int
main(int argc, char **argv)
{
	setvbuf(stdout, NULL, _IOLBF, 0);
	default_path(g.socket_path, sizeof(g.socket_path), "XDG_RUNTIME_DIR", ".cache", "psl-desktop/control.sock");
	default_path(g.attach_path, sizeof(g.attach_path), "XDG_RUNTIME_DIR", ".cache", "psl-desktop/attached");
	default_path(g.layout_path, sizeof(g.layout_path), "XDG_STATE_HOME", ".local/state", "psl-desktop/layout");
	snprintf(g.default_layout_path, sizeof(g.default_layout_path), "/etc/psl/desktop/default-layout");
	if (getenv("PSL_SPACED_FRAME_LOG") && strlen(getenv("PSL_SPACED_FRAME_LOG")) < sizeof(g.frame_log_path)) {
		strcpy(g.frame_log_path, getenv("PSL_SPACED_FRAME_LOG"));
	}
	if (argc == 3 && !strcmp(argv[1], "--check-layout")) {
		// Parse a layout file and print what was read. Exit status 0: well formed.
		static struct window tmp[MAX_WINDOWS];
		int n = layout_parse(argv[2], tmp, MAX_WINDOWS);
		if (n < 0) {
			printf("%s: %s\n", argv[2], n == -1 ? "cannot be opened" : "malformed");
			return 1;
		}
		for (int i = 0; i < n; i++) {
			char line[512];
			window_format(&tmp[i], line, sizeof(line));
			printf("%s\n", line);
		}
		return 0;
	}
	for (int i = 1; i < argc; i++) {
		char *dst = NULL;
		if (!strcmp(argv[i], "--socket")) {
			dst = g.socket_path;
		} else if (!strcmp(argv[i], "--layout")) {
			dst = g.layout_path;
		} else if (!strcmp(argv[i], "--default-layout")) {
			dst = g.default_layout_path;
		} else if (!strcmp(argv[i], "--attach-state")) {
			dst = g.attach_path;
		} else if (!strcmp(argv[i], "--frame-log")) {
			dst = g.frame_log_path;
		}
		if (!dst || i + 1 >= argc || strlen(argv[i + 1]) >= 256) {
			fprintf(stderr, "usage: psl-spaced [--socket PATH] [--layout PATH] [--default-layout PATH] "
			                "[--attach-state PATH] [--frame-log PATH]\n");
			return 2;
		}
		strcpy(dst, argv[++i]);
	}
	struct sigaction sa = {.sa_handler = on_signal, .sa_flags = SA_RESTART};
	sigaction(SIGINT, &sa, NULL);
	sigaction(SIGTERM, &sa, NULL);
	signal(SIGPIPE, SIG_IGN);

	const char *shell = getenv("PSL_SPACED_SHELL");
	g.shell = shell && !strcmp(shell, "1");
	const char *view = getenv("PSL_SPACED_VIEW");
	g.view = view && !strcmp(view, "1");
	if (g.view && !g.shell) {
		DIE("PSL_SPACED_VIEW=1 needs PSL_SPACED_SHELL=1");
	}
	if (!g.shell) {
		layout_load();
	}
	sp_config();
	if (sp_kbd_window(false)) {
		sp_kbd_window(false)->hidden = true; // the keyboard panel is in the layout; it starts hidden
	}
	// Windows that were attached before this process started (it is restarted after a runtime
	// failure): show them again.
	FILE *af = g.shell ? NULL : fopen(g.attach_path, "r");
	if (af) {
		char id[64], out[64];
		while (fscanf(af, "%63s %63s", id, out) == 2) {
			// Only windows the layout knows: a record left by an earlier session of the
			// compositor names outputs that are gone, and must not bring windows back.
			struct window *w = id_ok(id) ? window_find(id) : NULL;
			if (w) {
				snprintf(w->output_name, sizeof(w->output_name), "%s", out);
				logmsg("window %s: attached to %s (from the attach state)", w->id, w->output_name);
			}
		}
		fclose(af);
	}
	if (g.frame_log_path[0]) {
		mkdir_parents(g.frame_log_path);
		g.frame_log = fopen(g.frame_log_path, "a");
		if (!g.frame_log) {
			logmsg("cannot open the frame log %s: %s", g.frame_log_path, strerror(errno));
		}
	}

	if (g.view) {
		vw_start();
	}
	g.display = wl_display_connect(NULL);
	if (!g.display) {
		DIE("cannot connect to the Wayland compositor (WAYLAND_DISPLAY=%s)", getenv("WAYLAND_DISPLAY") ? getenv("WAYLAND_DISPLAY") : "");
	}
	g.registry = wl_display_get_registry(g.display);
	wl_registry_add_listener(g.registry, &registry_listener, NULL);
	wl_display_roundtrip(g.display);
	wl_display_roundtrip(g.display);
	if (!g.shm || !g.source_mgr || !g.copy_mgr) {
		DIE("the compositor lacks wl_shm, ext_output_image_capture_source_manager_v1 or ext_image_copy_capture_manager_v1");
	}
	if (g.shell) {
		sh_start();
	}
	if (g.view) {
		vw_open();
	}
	windows_bind_outputs();
	control_open();
	logmsg("ready, control socket %s, layout %s", g.socket_path, g.shell ? "by the shell" : g.layout_path);

	while (!g_stop && !g.exit_requested) {
		sp_tick();
		if (g.view) {
			vw_frame();
			continue;
		}
		if (!g.xr_ready) {
			if (ts_ns(now_mono()) >= ts_ns(g.xr_retry_at)) {
				if (!xr_init()) {
					g.xr_retry_at = now_mono();
					g.xr_retry_at.tv_sec += 3;
				}
			}
			pump(g.xr_ready ? 0 : 200);
			continue;
		}
		xr_poll_events();
		if (g.exit_requested) {
			break;
		}
		if (!g.session_running) {
			pump(20);
			continue;
		}
		pump(0);
		if (g.shell) {
			sh_xr_frame();
		} else {
			xr_frame();
		}
	}

	layout_save();
	logmsg("exiting after %lu frames", g.frames);
	if (g.shell) {
		sh_stop();
	}
	if (g.view) {
		vw_stop();
	} else if (g.xr_ready) {
		for (int i = 0; i < MAX_WINDOWS; i++) {
			if (g.windows[i].used) {
				window_xr_destroy(&g.windows[i]);
			}
		}
		xrDestroySpace(g.view_space);
		xrDestroySpace(g.stage_space);
		xrDestroySession(g.session);
		vkDestroyCommandPool(g.vk.device, g.vk.pool, NULL);
		vkDestroyDevice(g.vk.device, NULL);
		vkDestroyInstance(g.vk.instance, NULL);
		xrDestroyInstance(g.instance);
	}
	unlink(g.socket_path);
	return g.exit_requested && !g_stop ? 1 : 0;
}
