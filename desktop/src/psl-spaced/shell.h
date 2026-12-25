// SPDX-License-Identifier: BSL-1.0
/*
 * psl-spaced, third part: the spatial shell, desktop/docs/05-shell.md. The section numbers below refer to it.
 *
 *   - feeds the rules engine (shell_core) with head, eyes, hands and controllers and passes its events on: to
 *     psl-shell, to the events file, and to the applications as the events of a virtual mouse
 *   - the socket of psl-shell: the panels it draws and what the user does with them
 *   - the pictures: a pool of swapchains, uploads, and the list of layers
 *   - where the windows are, whether the headset is locked: kept for the next start of this program (a failure of the
 *     runtime ends it), in state.h
 *
 *   PSL_SPACED_SHELL=1             all of this instead of the layout file and the rules in space.h
 *   PSL_SPACED_SHELL_SOCKET=PATH   default $XDG_RUNTIME_DIR/psl-desktop/shell.sock
 *   PSL_SPACED_SHELL_SCALE=1|2     pixels per dp psl-shell is asked to draw with, default 1
 *   PSL_SPACED_ENVIRONMENT=1       a small picture around the user, but also without a GPU (6.6): for tests
 *
 * A window has the same index in sh.nodes as its node in the rules engine. Its size in dp is the size of its output
 * in pixels.
 *
 * This file is included by psl-spaced.c and uses its globals and helpers and those of space.h.
 */

#define SH_MAX_CHAINS 64
#define SH_WINDOW_CHAINS 4 // made before the first frame; more windows get theirs while frames are made, when they are seen
#define SH_LARGE_W 2700    // of a swapchain for a window that is larger than SC_MIN_W x SC_MIN_H: the largest there are (3.3)
#define SH_LARGE_H 1800
#define SH_MAX_PANELS (SC_MAX_NODES - MAX_WINDOWS)
#define SH_MAX_SIDE 4096   // of a canvas, pixels
#define SH_MAX_SCALE 4
#define SH_CORNER 32       // radius of the corners of a window, dp
#define SH_RIM 1           // transparent pixels around every picture: the runtime cuts a layer off hard at its edge
#define SH_EXPECTED 16
#define SH_BTN_LEFT 0x110 // linux/input-event-codes.h
#define SH_BTN_RIGHT 0x111
#define SH_CTRL 4 // the modifier Control: this bit in every keymap
// Every toolkit multiplies what a finger scrolls by something else. sh_scroll_units() makes up for it (4.5).
#define SH_SCROLL 0.33          // units for 1 dp: foot and psl-settings multiply by 3
#define SH_NOTCH 1.15 // so much further apart are two hands for one notch of the wheel (5.6)
#define SH_MS 1000000ll // ns
// A new window whose picture is one colour shows nothing yet: the application is still starting. After this time it is
// taken for what it is.
#define SH_EMPTY_MS 10000
// After a new size the compositor shows the old content once more, cut or on black, until the application has followed.
// Less than the 0.2 s between two sizes while a corner is pulled (3.3): otherwise nothing would be shown until the hand stops.
#define SH_RESIZE_SKIP_MS 120
// How long a window keeps the size the user has pulled it to while no picture of that size has come.
#define SH_RESIZE_WAIT_MS 3000
// An application that has closed its window leaves a black output, until that is taken away as well. For so long the last
// picture stays. It stays longer when psl-shell says that there is no window any more, but perhaps another one soon (8.2).
#define SH_BLACK_MS 1000
#define SH_VACANT_MS 3000
#define SH_RESTORE_MS 5000   // how long windows of the last run are waited for
#define SH_CHAIN_RETRY_MS 5000
#define SH_SAVE_AGAIN_MS 5000 // so long after the state file could not be written it is tried again
#define SH_MODE_AGAIN_MS 1000 // the same for the mode
#define SH_MESSAGES_MS 20 // longest time for messages of psl-shell between two frames

struct sh_rect
{
	int x0, y0, x1, y1; // pixels of a picture, the rim is outside of it; empty when x0 >= x1
};

// Swapchains are made before the first frame as far as possible and are never destroyed, only handed on: making one
// while the runtime is busy can block for 10 s, see SC_MIN_W.
struct sh_chain
{
	XrSwapchain handle;
	int w, h;    // of the largest picture; the images have the rim as well
	bool window; // for windows, not for panels
	int owner;   // the node whose picture is in it, or -1; SC_MAX_NODES and more: a ghost
	uint32_t count;
	VkImage images[MAX_IMAGES];
	struct sh_rect stale[MAX_IMAGES]; // the part of each image that is not up to date
};

struct sh_canvas
{
	int fd;      // memory of psl-shell, -1: none
	double w, h; // dp
	int pw, ph;  // pixels
};

struct sh_panel
{
	struct sh_canvas on, next; // the canvas in use, and the one that replaces it with its first commit
	uint32_t *px;              // the picture of the last commit, as the runtime wants it (8.4)
	struct sc_region regions[SC_MAX_REGIONS]; // those that belong to next
	int nregions;                             // -1: none have come
	bool show;                                // asked for before the first commit
	char from[SC_NAME];
	char parent[SC_NAME]; // what it is attached to, also while that does not exist; "": nothing
	double ax, ay, lift;
	enum sc_align align;
	unsigned long commits;
};

struct sh_told // what psl-shell knows about a window
{
	bool sent;
	int w, h;
	bool visible, min, locked, only, focus;
	int space;
	char host[SC_NAME]; // the main window of its group, "": it is alone
	int seat;
	bool stacked;
};

enum sh_law // how the program in a window scrolls (4.5)
{
	SH_LAW_NONE,
	SH_LAW_GTK3,
	SH_LAW_NETSURF,
};

struct sh_window
{
	struct window *w;
	struct zwlr_virtual_pointer_v1 *pointer;
	enum sh_law law;
	double dialog[4];   // one that is open in it: x, y, w, h, 0: there is none
	double inside[2];   // the drag that scrolls has begun in that: its size then, 0: beside it
	double dx, dy;      // of the drag that scrolls: what the application has got
	int notches;        // of the zoom: the same
	int64_t since_ns;   // attached
	int want_w, want_h; // size the user has pulled it to, valid until want_ns
	int64_t want_ns;
	uint32_t new_w, new_h; // the last picture had this size, which is not the one that is shown
	unsigned long new_n;   // its number
	int64_t new_ns;
	int64_t black_ns; // since when the output has been black, 0: it is not
	bool vacant;      // psl-shell has said that there is no window on it
	struct sh_told told;
};

struct sh_spot // where the mouse of the applications is
{
	int node;            // -1: nowhere
	uint32_t x, y, w, h; // the pixel, and the size of what it is a part of
};

struct sh_node
{
	int chain;    // or -1
	int pw, ph;   // size of the picture in it, pixels
	bool dirty;   // there is a newer picture than the one in it
	unsigned long uploads;
	struct sh_panel panel;
	struct sh_window win;
};

struct sh_ghost // the last picture of a node that is gone and still fades out (3.11)
{
	int chain, pw, ph;
};

struct sh_place // one window in the state file
{
	char id[SC_NAME], output[64];
	double p[3], q[4], width; // width 0: it has not come up yet
	int w, h;
	bool min, locked;
	int space;
	char host[SC_NAME]; // the main window of its group, "": it is alone; the rest is for a group only
	int seat;
	bool stacked;
	double centre[3];
};

struct sh_stand // a space there: sc_stand, but for the row
{
	bool known, left;
	double p[3], yaw, front, left_at[4]; // left_at: x, y, z, yaw
};

struct sh_state // all of it (8.9)
{
	int scenery; // what is around the user (6.6)
	double immersion;
	int space; // where the user is, 0: psl-shell has not said the number yet
	int nwindows;
	struct sh_place windows[MAX_WINDOWS]; // the one used last at the end
	struct sh_stand stands[SC_MAX_SPACE + 1];
};

struct sh_watch // who may see the desktop (6.8, 6.9)
{
	bool said;      // somebody has said which mode it is: psl-shell, or the last run
	enum sc_mode mode;
	int worn;       // the headset: 1, 0; -1: nobody has ever said
	int64_t off_ns; // since when it is not worn, sh_boot()
	bool due;       // and has not been locked for that yet
	int lock_after; // s; -1: there is no PIN
};

static struct
{
	struct sc core;
	struct sh_node nodes[SC_MAX_NODES];
	struct mo motion;
	bool moves; // the setting: with animations
	struct sh_ghost ghosts[MO_GHOSTS];

	// psl-shell
	char path[256];
	int listen_fd, fd;
	bool greeted; // it has said hello
	bool broken;  // it does not read, or the connection has ended
	bool quiet;   // what happens now is not told to it
	int scale;
	struct sm_msg in;
	int in_fd; // came with the message, -1: none, or somebody has taken it
	struct sm_out out;
	struct
	{
		char id[SC_NAME], from[SC_NAME];
		int space;
	} expected[SH_EXPECTED];
	int nexpected; // counts all that have come

	struct sh_spot spot; // the last one that was sent

	char *photo;      // the file of the picture psl-shell waits for (8.8), before it has been begun; NULL: none
	int64_t photo_ns; // then it is begun in any case

	// pictures
	struct sh_chain chains[SH_MAX_CHAINS];
	int nchains;
	int64_t chain_retry_ns;
	bool chain_made; // in this frame
	struct sh_chain veil; // one colour: black
	int veil_alpha;       // of the picture in it, -1: none
	struct staging staging;
	uint8_t blend[256][256];              // [alpha][colour]: 8.4
	uint8_t corner[SH_CORNER][SH_CORNER]; // how much of a pixel is inside the round upper left corner

	bool named;     // psl-shell has said which space the user is in (3.12)
	bool eyes_told; // and has been told that there are eyes
	double eyes[6]; // the setting (4.6)
	bool exact;     // it does not count: a mouse stands for the eyes, and it is right (8.7)

	// state.h
	char state_path[256], mode_path[256];
	long session; // process id of the compositor: the names of its outputs mean something in this session only
	struct sh_state saved, restore;
	int nrestore; // windows of the last run that are not back yet
	int64_t restore_ns;
	struct sh_watch watch, watch_saved;
	int64_t watch_ns; // when it is tried again to write it
} sh = {.listen_fd = -1, .fd = -1, .in_fd = -1, .spot.node = -1, .veil_alpha = -1, .moves = true, .watch = {.worn = -1, .lock_after = -1}};

// What is around the user (6.6).
static struct
{
	struct su su;    // which picture, how far it is open
	int scenery;     // the setting, as env_find() says; -1: none
	const char *can; // "yes"; "no": the runtime has no layer for it; "cpu": there is no GPU
	struct sh_scene
	{
		struct sh_chain c;
		unsigned number;  // of the picture in it, 0: none
		int rows;         // so many of its rows are there
	} inside, next;       // the one that is shown, and the other one of surround.h
	struct sh_chain ring; // where it ends
	unsigned ring_number; // of the picture in it
	int ring_open;        // it belongs to this opening
	double ready_t;       // the last time that nobody had to wait for a picture
	bool late;            // psl-shell has been told that somebody does
	XrCompositionLayerEquirect2KHR layers[2];
	XrCompositionLayerColorScaleBiasKHR scale;
} sh_around = {.scenery = -1, .can = "no"};

static int64_t
sh_mono(void)
{
	return ts_ns(now_mono());
}

// The clock of the rules: that of the recording when one is replayed. ns
static int64_t
sh_now(void)
{
	return sp.clock_on ? sp.clock_time : sh_mono();
}

static double
sh_seconds(void)
{
	return (double)sh_now() / 1e9;
}

static bool
sh_is_window(int n)
{
	return n >= 0 && sh.core.nodes[n].used && sh.core.nodes[n].kind == SC_WINDOW;
}

static bool
sh_is_panel(int n)
{
	return n >= 0 && sh.core.nodes[n].used && sh.core.nodes[n].kind != SC_WINDOW;
}

/*
 * Messages to psl-shell.
 */

static struct sm_out *
sh_msg(const char *verb)
{
	sm_begin(&sh.out, verb);
	return &sh.out;
}

// Never waits. The socket holds some hundred messages; whoever does not read them is let go (sh_receive).
static void
sh_send(void)
{
	if (sh.fd < 0 || sh.broken || sm_send(sh.fd, &sh.out, -1) == 0) {
		return;
	}
	if (sh.out.bad) {
		logmsg("shell: a message is too long and was not sent");
		return;
	}
	logmsg("shell: psl-shell does not take messages: %s", strerror(errno));
	sh.broken = true;
}

static void sh_error(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void
sh_error(const char *fmt, ...)
{
	char text[256];
	va_list ap;
	va_start(ap, fmt);
	vsnprintf(text, sizeof(text), fmt, ap);
	va_end(ap);
	sm_str(sh_msg("error"), "text", text);
	sh_send();
}

static int
sh_older(const void *a, const void *b)
{
	const struct sc_node *x = &sh.core.nodes[*(const int *)a], *y = &sh.core.nodes[*(const int *)b];
	return (x->used_n > y->used_n) - (x->used_n < y->used_n);
}

// All windows, the one that was used last at the end.
static int
sh_by_use(int out[MAX_WINDOWS])
{
	int count = 0;
	for (int n = 0; n < SC_MAX_NODES; n++) {
		if (sh_is_window(n)) {
			out[count++] = n;
		}
	}
	qsort(out, (size_t)count, sizeof(out[0]), sh_older);
	return count;
}

// Whether the hand holds this window: its content, a corner or its bar.
static bool
sh_pinched(int n)
{
	const struct sc *c = &sh.core;
	const int at = c->press.active ? c->press.node : -1;
	return at == n || (at >= 0 && c->nodes[at].kind == SC_BAR && c->nodes[at].parent == n);
}

// Tells psl-shell about every window that has changed. Called between two frames, so what one frame changes is one
// message. They come in the order in which they were used: a psl-shell that has just started cannot know it otherwise.
static void
sh_tell_windows(void)
{
	const struct sc *c = &sh.core;
	int order[MAX_WINDOWS], count = sh.greeted ? sh_by_use(order) : 0;
	for (int i = 0; i < count; i++) {
		int n = order[i];
		const struct sc_node *node = &c->nodes[n];
		if (!node->placed) {
			continue; // psl-shell learns of a window when it comes up
		}
		struct sh_window *win = &sh.nodes[n].win;
		struct sh_told now;
		memset(&now, 0, sizeof(now)); // compared as a whole
		now.sent = true;
		now.w = (int)lround(node->w_dp);
		now.h = (int)lround(node->h_dp);
		now.visible = node->visible;
		now.min = node->min;
		now.locked = node->locked;
		now.only = c->only == n;
		now.focus = c->focus == n;
		now.space = sh.named ? node->space : 0;
		if (node->host >= 0) {
			snprintf(now.host, sizeof(now.host), "%s", c->nodes[node->host].id);
			now.seat = sc_seat(c, n);
			now.stacked = node->stacked;
		}
		if (!memcmp(&now, &win->told, sizeof(now))) {
			continue;
		}
		bool pinched = now.focus && !win->told.focus && sh_pinched(n); // psl-shell must know that for the keyboard (9.8)
		win->told = now;
		struct sm_out *o = sh_msg("window");
		sm_str(o, "id", node->id);
		sm_str(o, "output", win->w->output_name);
		sm_int(o, "w", now.w);
		sm_int(o, "h", now.h);
		sm_int(o, "visible", now.visible);
		sm_int(o, "min", now.min);
		sm_int(o, "locked", now.locked);
		sm_int(o, "only", now.only);
		sm_int(o, "focus", now.focus);
		if (pinched) {
			sm_int(o, "pinched", 1);
		}
		sm_int(o, "space", now.space);
		if (now.host[0]) {
			sm_str(o, "host", now.host);
			sm_int(o, "seat", now.seat);
			sm_int(o, "stacked", now.stacked);
		}
		sh_send();
	}
}

/*
 * The events file (8.6). Names come from psl-shell: whatever is not plain ASCII is escaped, so that a line is always
 * JSON.
 */

static void
sh_json_str(char *out, size_t cap, const char *s) // with its quotes; cut when it does not fit
{
	size_t n = 0;
	out[n++] = '"';
	for (; *s && n + 8 < cap; s++) {
		unsigned char ch = (unsigned char)*s;
		if (ch < ' ' || ch > '~' || ch == '"' || ch == '\\') {
			n += (size_t)snprintf(out + n, cap - n, "\\u%04x", ch);
		} else {
			out[n++] = (char)ch;
		}
	}
	out[n++] = '"';
	out[n] = 0;
}

static void
sh_log_str(const char *key, const char *value)
{
	char text[8 * SC_NAME];
	sh_json_str(text, sizeof(text), value);
	fprintf(sp.events, ",\"%s\":%s", key, text);
}

static void
sh_log_num(const char *key, double value)
{
	fprintf(sp.events, ",\"%s\":%.9g", key, value);
}

static void
sh_log_flag(const char *key, bool value)
{
	fprintf(sp.events, ",\"%s\":%s", key, value ? "true" : "false");
}

static void
sh_log_begin(const char *type, int n) // n: node, or -1
{
	unsigned long long frame = sp.clock_on ? sp.clock_frame : g.frames + 1;
	fprintf(sp.events, "{\"t\":%lld,\"frame\":%llu,\"type\":\"%s\"", (long long)sh_now(), frame, type);
	if (n >= 0) {
		sh_log_str("object", sh.core.nodes[n].id);
	} else {
		fputs(",\"object\":null", sp.events);
	}
	sp.nevents++;
}

static void
sh_log_end(void)
{
	fputs("}\n", sp.events);
	fflush(sp.events);
}

static void
sh_log_event(const struct sc_event *e)
{
	if (!sp.events) {
		return;
	}
	const struct sc *c = &sh.core;
	const struct sc_node *n = e->node >= 0 ? &c->nodes[e->node] : NULL;
	bool window = n && n->kind == SC_WINDOW;
	bool move = e->type == SC_EV_WINDOW_MOVE, resize = e->type == SC_EV_WINDOW_RESIZE, drag = e->type == SC_EV_DRAG;
	bool zoom = e->type == SC_EV_ZOOM;
	bool press = e->type == SC_EV_DOWN || e->type == SC_EV_LONG || e->type == SC_EV_UP || e->type == SC_EV_CLICK;
	const char *region = n && e->region >= 0 && e->region < n->nregions ? n->regions[e->region].name : NULL;
	// Which key it was does not get into the file.
	bool typed = region && (n->kind == SC_KEYBOARD || n->kind == SC_PIN) && !strncmp(region, "key:", 4);
	sh_log_begin(sc_event_name(e->type), e->node);
	if (e->type == SC_EV_JOIN) {
		sh_log_str("with", c->nodes[e->other].id);
	}
	if (region) {
		sh_log_str("region", typed ? "key" : region);
	}
	if (e->corner >= 0) {
		fprintf(sp.events, ",\"corner\":%d", e->corner);
	}
	if (e->by != SC_BY_NONE) {
		sh_log_str("by", sc_source_name(e->by));
	}
	if (move || resize || drag || zoom || e->type == SC_EV_IMMERSION) {
		sh_log_str("phase", sc_phase_name(e->phase));
	}
	if (!typed && (press || drag || zoom || e->type == SC_EV_POINT)) {
		sh_log_num("x", e->x);
		sh_log_num("y", e->y);
	}
	if (drag) {
		sh_log_num("dx", e->dx);
		sh_log_num("dy", e->dy);
	}
	if (resize) {
		sh_log_num("w", e->w_dp);
		sh_log_num("h", e->h_dp);
	}
	if (zoom || e->type == SC_EV_IMMERSION || e->type == SC_EV_DOT) {
		sh_log_num("value", e->type == SC_EV_DOT ? c->dot : e->value);
	}
	if (e->type == SC_EV_LOCKED || e->type == SC_EV_SHOWN || e->type == SC_EV_SAFETY || e->type == SC_EV_JOIN || e->type == SC_EV_EYES) {
		sh_log_flag("on", e->flag);
	}
	if (drag || e->type == SC_EV_UP) {
		sh_log_flag("held", drag ? e->held : e->flag);
	}
	if (e->type == SC_EV_SHOWN || e->type == SC_EV_DOT) {
		sh_log_str("why", e->type == SC_EV_DOT ? sc_dot_name(e->dot) : sc_reason_name(e->reason));
	}
	if (e->type == SC_EV_ACTION) {
		sh_log_str("action", sc_action_name(e->action));
	}
	if (window && (move || resize || e->type == SC_EV_SHOWN)) {
		fprintf(sp.events, ",\"p\":[%.9g,%.9g,%.9g],\"q\":[%.9g,%.9g,%.9g,%.9g],\"mpdp\":%.9g", n->pose.p[0], n->pose.p[1],
		        n->pose.p[2], n->pose.q[0], n->pose.q[1], n->pose.q[2], n->pose.q[3], n->mpdp);
	}
	sh_log_end();
}

/*
 * The mouse of the applications (4.5).
 */

static uint32_t
sh_ms(void)
{
	return (uint32_t)(sh_mono() / SH_MS);
}

static void
sh_log_pointer(int n, const char *what)
{
	sh_log_begin("pointer", n);
	sh_log_str("do", what);
}

// The pixel the point is in, as a part of the window: right also while the output has not got the size of the window yet.
static struct sh_spot
sh_spot(int n, double x, double y)
{
	double w = fmax(1, sh.core.nodes[n].w_dp), h = fmax(1, sh.core.nodes[n].h_dp);
	x = fmin(fmax(x, 0), w - 1);
	y = fmin(fmax(y, 0), h - 1);
	return (struct sh_spot){.node = n, .x = (uint32_t)x, .y = (uint32_t)y, .w = (uint32_t)w, .h = (uint32_t)h};
}

// The pointer belongs to the display of the window. sway forgets that when it reads its configuration again, and a click
// lands in another window: the command "pointers" makes new ones. The new one comes first, it lets go of what is held.
static void
sh_pointer_make(int n)
{
	struct sh_window *win = &sh.nodes[n].win;
	struct zwlr_virtual_pointer_v1 *old = win->pointer;
	win->pointer = NULL;
	if (win->w->out && g.vptr_mgr) {
		win->pointer = zwlr_virtual_pointer_manager_v1_create_virtual_pointer_with_output(g.vptr_mgr, g.seat, win->w->out->wl_output);
	}
	if (old) {
		zwlr_virtual_pointer_v1_destroy(old);
	}
}

static void
sh_pointer_move(int n, double x, double y)
{
	struct zwlr_virtual_pointer_v1 *p = sh.nodes[n].win.pointer;
	sh.spot = sh_spot(n, x, y);
	zwlr_virtual_pointer_v1_motion_absolute(p, sh_ms(), sh.spot.x, sh.spot.y, sh.spot.w, sh.spot.h);
	zwlr_virtual_pointer_v1_frame(p);
	if (sp.events) {
		sh_log_pointer(n, "move");
		sh_log_num("x", sh.spot.x);
		sh_log_num("y", sh.spot.y);
		sh_log_end();
	}
}

// A hand trembles: most steps of a point that is followed stay on the pixel, and nobody need hear of those.
static void
sh_pointer_follow(int n, double x, double y)
{
	struct sh_spot to = sh_spot(n, x, y);
	if (memcmp(&to, &sh.spot, sizeof(to)) != 0) {
		sh_pointer_move(n, x, y);
	}
}

static void
sh_pointer_button(int n, uint32_t button, bool down)
{
	struct zwlr_virtual_pointer_v1 *p = sh.nodes[n].win.pointer;
	zwlr_virtual_pointer_v1_button(p, sh_ms(), button, down ? WL_POINTER_BUTTON_STATE_PRESSED : WL_POINTER_BUTTON_STATE_RELEASED);
	zwlr_virtual_pointer_v1_frame(p);
	if (sp.events) {
		sh_log_pointer(n, down ? "down" : "up");
		sh_log_str("button", button == SH_BTN_LEFT ? "left" : "right");
		sh_log_end();
	}
}

static void
sh_pointer_click(int n, double x, double y, uint32_t button)
{
	sh_pointer_move(n, x, y);
	sh_pointer_button(n, button, true);
	sh_pointer_button(n, button, false);
}

// A step of 0 would mean that the finger has left. The compositor takes axis_source for the axis named last, so it
// comes after it.
static void
sh_pointer_axis(int n, uint32_t axis, wl_fixed_t step)
{
	struct zwlr_virtual_pointer_v1 *p = sh.nodes[n].win.pointer;
	if (step != 0) {
		zwlr_virtual_pointer_v1_axis(p, sh_ms(), axis, step);
		zwlr_virtual_pointer_v1_axis_source(p, WL_POINTER_AXIS_SOURCE_FINGER);
	}
}

// dp of the width and of the height of a window that are around what is scrolled in it.
static const double sh_bars[][2] = {
    [SH_LAW_GTK3] = {170, 115}, // of the files: the places on the left; the bars, and the head that the list has in one of its views
    [SH_LAW_NETSURF] = {16, 64},
};

// How much makes the contents go 1 dp. side: how much of them can be seen, in the direction in which they go.
static double
sh_scroll_units(enum sh_law law, double side)
{
	switch (law) {
	case SH_LAW_GTK3: return 10 / pow(fmax(side, 50), 2.0 / 3);
	case SH_LAW_NETSURF: return 100 / fmax(side, 50);
	case SH_LAW_NONE: break;
	}
	return SH_SCROLL;
}

// The held point is dx, dy from where it began. The content follows it, so the application scrolls the other way. What
// is less than the smallest step of the protocol comes with the next one.
static void
sh_pointer_scroll(int n, double dx, double dy)
{
	struct sh_window *win = &sh.nodes[n].win;
	const bool in = win->inside[1] > 0; // the dialogs of the browser are GTK's
	const enum sh_law law = in ? SH_LAW_GTK3 : win->law;
	const double across = sh_scroll_units(law, (in ? win->inside[0] : sh.core.nodes[n].w_dp) - sh_bars[law][0]);
	const double down = sh_scroll_units(law, (in ? win->inside[1] : sh.core.nodes[n].h_dp) - sh_bars[law][1]);
	wl_fixed_t x = wl_fixed_from_double((win->dx - dx) * across), y = wl_fixed_from_double((win->dy - dy) * down);
	if (x == 0 && y == 0) {
		return;
	}
	double went_x = wl_fixed_to_double(x) / across, went_y = wl_fixed_to_double(y) / down;
	win->dx -= went_x;
	win->dy -= went_y;
	sh_pointer_axis(n, WL_POINTER_AXIS_VERTICAL_SCROLL, y);
	sh_pointer_axis(n, WL_POINTER_AXIS_HORIZONTAL_SCROLL, x);
	zwlr_virtual_pointer_v1_frame(win->pointer);
	if (sp.events) {
		sh_log_pointer(n, "scroll");
		sh_log_num("dx", went_x);
		sh_log_num("dy", went_y);
		sh_log_end();
	}
}

static void
sh_pointer_stop(int n)
{
	struct zwlr_virtual_pointer_v1 *p = sh.nodes[n].win.pointer;
	zwlr_virtual_pointer_v1_axis_stop(p, sh_ms(), WL_POINTER_AXIS_VERTICAL_SCROLL);
	zwlr_virtual_pointer_v1_axis_source(p, WL_POINTER_AXIS_SOURCE_FINGER);
	zwlr_virtual_pointer_v1_axis_stop(p, sh_ms(), WL_POINTER_AXIS_HORIZONTAL_SCROLL);
	zwlr_virtual_pointer_v1_axis_source(p, WL_POINTER_AXIS_SOURCE_FINGER);
	zwlr_virtual_pointer_v1_frame(p);
	if (sp.events) {
		sh_log_pointer(n, "stop");
		sh_log_end();
	}
}

// With Ctrl held down: most applications then show their content larger (up) or smaller.
static void
sh_pointer_notch(int n, bool up)
{
	struct zwlr_virtual_pointer_v1 *p = sh.nodes[n].win.pointer;
	zwlr_virtual_pointer_v1_axis_discrete(p, sh_ms(), WL_POINTER_AXIS_VERTICAL_SCROLL, wl_fixed_from_int(up ? -15 : 15), up ? -1 : 1);
	zwlr_virtual_pointer_v1_axis_source(p, WL_POINTER_AXIS_SOURCE_WHEEL);
	zwlr_virtual_pointer_v1_frame(p);
	if (sp.events) {
		sh_log_pointer(n, up ? "larger" : "smaller");
		sh_log_end();
	}
}

// Two hands: the wheel with Ctrl. A notch is only taken back when the hands are as far apart as before it: they tremble.
// Ctrl is down from the beginning to the end, because it may come later than the wheel: while Chinese is typed with a real
// keyboard, the keys go through psl-shell.
static void
sh_zoom(const struct sc_event *e)
{
	struct sh_window *win = &sh.nodes[e->node].win;
	if (!sp_vkbd_open()) {
		return;
	}
	if (e->phase == SC_BEGIN) {
		win->notches = 0;
		sh_pointer_move(e->node, e->x, e->y);
		zwp_virtual_keyboard_v1_modifiers(sp.vkbd, SH_CTRL, 0, 0, 0);
	} else if (e->phase != SC_MOVE) {
		zwp_virtual_keyboard_v1_modifiers(sp.vkbd, 0, 0, 0, 0);
		return;
	}
	double at = log(e->value) / log(SH_NOTCH);
	for (; at >= win->notches + 1; win->notches++) {
		sh_pointer_notch(e->node, true);
	}
	for (; at <= win->notches - 1; win->notches--) {
		sh_pointer_notch(e->node, false);
	}
}

// Pinch and move.
static void
sh_scroll(const struct sc_event *e)
{
	struct sh_window *win = &sh.nodes[e->node].win;
	if (e->phase == SC_BEGIN) {
		const double x = e->x - e->dx, y = e->y - e->dy, *d = win->dialog;
		const bool in = x >= d[0] && y >= d[1] && x < d[0] + d[2] && y < d[1] + d[3];
		win->dx = win->dy = 0;
		win->inside[0] = in ? d[2] : 0;
		win->inside[1] = in ? d[3] : 0;
		sh_pointer_move(e->node, x, y);
	}
	if (e->phase != SC_CANCEL) {
		sh_pointer_scroll(e->node, e->dx, e->dy);
	}
	if (e->phase == SC_END || e->phase == SC_CANCEL) {
		sh_pointer_stop(e->node);
	}
}

// Pinch, hold and move: the left button is held down.
static void
sh_pull(const struct sc_event *e)
{
	if (e->phase == SC_BEGIN) {
		sh_pointer_move(e->node, e->x - e->dx, e->y - e->dy);
		sh_pointer_button(e->node, SH_BTN_LEFT, true);
	}
	if (e->phase != SC_CANCEL) {
		sh_pointer_follow(e->node, e->x, e->y);
	}
	if (e->phase == SC_END || e->phase == SC_CANCEL) {
		sh_pointer_button(e->node, SH_BTN_LEFT, false);
	}
}

static void
sh_to_application(const struct sc_event *e)
{
	if (!sh.nodes[e->node].win.pointer) {
		return;
	}
	if (e->type == SC_EV_POINT) {
		sh_pointer_follow(e->node, e->x, e->y);
	} else if (e->type == SC_EV_CLICK) {
		sh_pointer_click(e->node, e->x, e->y, SH_BTN_LEFT);
	} else if (e->type == SC_EV_UP && e->flag) {
		sh_pointer_click(e->node, e->x, e->y, SH_BTN_RIGHT);
	} else if (e->type == SC_EV_DRAG && e->held) {
		sh_pull(e);
	} else if (e->type == SC_EV_DRAG) {
		sh_scroll(e);
	} else if (e->type == SC_EV_ZOOM) {
		sh_zoom(e);
	}
}

/*
 * Events of the rules engine.
 */

static void
sh_to_shell(const struct sc_event *e) // 8.3
{
	const struct sc_node *n = e->node >= 0 ? &sh.core.nodes[e->node] : NULL;
	bool window = n && n->kind == SC_WINDOW, eyes = e->type == SC_EV_DOT || e->type == SC_EV_EYES;
	struct sm_out *o = sh_msg(eyes ? "eyes" : e->type == SC_EV_WINDOW_MOVE ? "moved" : sc_event_name(e->type));
	if (n) {
		sm_str(o, "id", n->id);
	}
	if (n && !window && e->region >= 0 && e->region < n->nregions) {
		sm_str(o, "region", n->regions[e->region].name);
	}
	switch (e->type) {
	case SC_EV_HOVER: break;
	case SC_EV_DOWN:
	case SC_EV_LONG:
	case SC_EV_CLICK:
	case SC_EV_UP:
		if (window) {
			return;
		}
		sm_num(o, "x", e->x);
		sm_num(o, "y", e->y);
		sm_str(o, "by", sc_source_name(e->by));
		if (e->type == SC_EV_UP) {
			sm_int(o, "long", e->flag);
		}
		break;
	case SC_EV_DRAG:
		if (window) {
			return;
		}
		sm_str(o, "phase", sc_phase_name(e->phase));
		sm_num(o, "x", e->x);
		sm_num(o, "y", e->y);
		sm_num(o, "dx", e->dx);
		sm_num(o, "dy", e->dy);
		sm_int(o, "held", e->held);
		break;
	case SC_EV_WINDOW_RESIZE:
		// Pulled past the largest size only the picture gets larger (3.3). A new swapchain for every such size would stay
		// until the session ends.
		sm_int(o, "w", lround(fmin(e->w_dp, sh.core.cfg.max_w)));
		sm_int(o, "h", lround(fmin(e->h_dp, sh.core.cfg.max_h)));
		sm_str(o, "phase", sc_phase_name(e->phase));
		break;
	case SC_EV_SHOWN:
		if (window) {
			return; // sh_tell_windows()
		}
		sm_int(o, "on", e->flag);
		sm_str(o, "why", sc_reason_name(e->reason));
		break;
	case SC_EV_IMMERSION:
		sm_num(o, "value", e->value);
		sm_str(o, "phase", sc_phase_name(e->phase));
		break;
	case SC_EV_ACTION:
		sm_str(o, "name", sc_action_name(e->action));
		sm_str(o, "by", sc_source_name(e->by));
		break;
	case SC_EV_SAFETY: sm_int(o, "on", e->flag); break;
	case SC_EV_WINDOW_MOVE:
		if (e->phase != SC_END || !(window || n->kind == SC_KEYBOARD)) {
			return;
		}
		if (!window) {
			sm_num(o, "distance", e->value); // the shell remembers it (3.8)
		}
		break;
	case SC_EV_JOIN:
		sm_str(o, "with", sh.core.nodes[e->other].id);
		sm_int(o, "on", e->flag);
		break;
	case SC_EV_DOT:
		sm_int(o, "ok", e->dot == SC_DOT_OK);
		sm_int(o, "n", sh.core.dot);
		if (e->dot != SC_DOT_OK) {
			sm_str(o, "why", sc_dot_name(e->dot));
		}
		break;
	case SC_EV_EYES: sm_int(o, "lost", e->flag); break;
	default: return;
	}
	sh_send();
}

// The drop beside the corner of a window is held as long as the user pulls there (8.3). The rules engine only says that the
// window gets another size.
static void
sh_corner_held(const struct sc_event *e)
{
	for (int n = 0; n < SC_MAX_NODES; n++) {
		const struct sc_node *drop = &sh.core.nodes[n];
		if (sh_is_panel(n) && drop->kind == SC_CORNER && e->phase != SC_MOVE) {
			sh_to_shell(&(struct sc_event){.type = e->phase == SC_BEGIN ? SC_EV_DOWN : SC_EV_UP, .node = n, .region = 0,
			                               .x = drop->w_dp / 2, .y = drop->h_dp / 2, .by = e->by, .corner = -1});
		}
	}
}

// The application has got a click: perhaps into a field where something can be typed (9.8).
static void
sh_tell_tap(const struct sc_event *e)
{
	struct sm_out *o = sh_msg("tap");
	sm_str(o, "id", sh.core.nodes[e->node].id);
	sm_num(o, "x", e->x);
	sm_num(o, "y", e->y);
	sh_send();
}

// Everything the rules engine has to say. Called after every step and after everything that asks it for something.
static void
sh_drain(void)
{
	struct sc_event e;
	while (sc_event_next(&sh.core, &e)) {
		sh_log_event(&e);
		if (sh.greeted && !sh.quiet) {
			sh_to_shell(&e);
			if (e.type == SC_EV_WINDOW_RESIZE) {
				sh_corner_held(&e);
			}
		}
		if (e.node >= 0 && sh.core.nodes[e.node].kind == SC_WINDOW && e.region < 0) {
			sh_to_application(&e);
			if (e.type == SC_EV_CLICK && sh.nodes[e.node].win.pointer && sh.greeted && !sh.quiet) {
				sh_tell_tap(&e);
			}
		}
		if (e.type == SC_EV_WINDOW_RESIZE) {
			struct sh_window *win = &sh.nodes[e.node].win;
			win->want_w = (int)lround(e.w_dp);
			win->want_h = (int)lround(e.h_dp);
			win->want_ns = sh_mono() + SH_RESIZE_WAIT_MS * SH_MS;
		}
	}
}

/*
 * Pictures: swapchains.
 */

static double
sh_decode(double v) // sRGB, 0 ... 1
{
	return v <= 0.04045 ? v / 12.92 : pow((v + 0.055) / 1.055, 2.4);
}

static double
sh_encode(double v)
{
	return v <= 0.0031308 ? v * 12.92 : 1.055 * pow(v, 1 / 2.4) - 0.055;
}

static void
sh_tables(void)
{
	for (int a = 0; a < 256; a++) {
		for (int v = 0; v < 256; v++) {
			// v is a colour that was multiplied by a as it is encoded; the runtime multiplies light.
			double colour = a ? fmin(1, (double)v / a) : 0;
			sh.blend[a][v] = a == 255 ? (uint8_t)v : (uint8_t)lround(255 * sh_encode(sh_decode(colour) * a / 255));
		}
	}
	for (int y = 0; y < SH_CORNER; y++) {
		for (int x = 0; x < SH_CORNER; x++) {
			double inside = SH_CORNER + 0.5 - hypot(SH_CORNER - x - 0.5, SH_CORNER - y - 0.5);
			sh.corner[y][x] = (uint8_t)lround(255 * fmin(fmax(inside, 0), 1));
		}
	}
}

static struct sh_rect
sh_union(struct sh_rect a, struct sh_rect b)
{
	if (a.x0 >= a.x1) {
		return b;
	}
	if (b.x0 >= b.x1) {
		return a;
	}
	return (struct sh_rect){a.x0 < b.x0 ? a.x0 : b.x0, a.y0 < b.y0 ? a.y0 : b.y0, a.x1 > b.x1 ? a.x1 : b.x1,
	                        a.y1 > b.y1 ? a.y1 : b.y1};
}

static bool
sh_chain_make(struct sh_chain *c, int w, int h, bool once)
{
	*c = (struct sh_chain){.w = w, .h = h, .owner = -1};
	if (!xr_ok(swapchain_create((uint32_t)w + 2 * SH_RIM, (uint32_t)h + 2 * SH_RIM, once, &c->handle), "xrCreateSwapchain")) {
		return false;
	}
	c->count = swapchain_images(c->handle, c->images);
	return true;
}

static int
sh_chain_add(int w, int h, bool window) // -1: failed
{
	if (sh.nchains >= SH_MAX_CHAINS || !sh_chain_make(&sh.chains[sh.nchains], w, h, false)) {
		return -1;
	}
	sh.chains[sh.nchains].window = window;
	return sh.nchains++;
}

static bool
sh_large(int w, int h) // 8.4: a window of this size does not fit into one of the usual swapchains
{
	return w > SC_MIN_W || h > SC_MIN_H;
}

// Before the first frame, while the runtime has nothing to draw.
static void
sh_xr_ready(void)
{
	static const struct
	{
		int w, h, count;
	} sizes[] = {{2304, 1792, 2}, {1792, 1184, 1}, {2880, 592, 1}, {1024, 1472, 2}, {1024, 256, 2}, {576, 448, 1}, {640, 256, 22}}; // for 2 pixels per dp
	int64_t t0 = sh_mono();
	double mb = 0;
	if (!sh_chain_make(&sh.veil, 16, 16, false)) {
		DIE("shell: not a single swapchain can be made");
	}
	for (size_t i = 0; i < sizeof(sizes) / sizeof(sizes[0]); i++) {
		for (int k = 0; k < sizes[i].count; k++) {
			sh_chain_add(sizes[i].w * sh.scale / 2, sizes[i].h * sh.scale / 2, false);
		}
	}
	int seen[2] = {0, 0}; // windows of the last run that will be in view, and the large ones
	for (int i = 0; i < sh.nrestore; i++) {
		const struct sh_place *p = &sh.restore.windows[i];
		seen[sh_large(p->w, p->h)] += p->space == sh.core.space && !p->min;
	}
	for (int k = 0; k < SH_WINDOW_CHAINS || k < seen[0]; k++) {
		sh_chain_add(SC_MIN_W, SC_MIN_H, true);
	}
	for (int k = 0; k < seen[1]; k++) {
		sh_chain_add(SH_LARGE_W, SH_LARGE_H, true);
	}
	for (int i = 0; i < sh.nchains; i++) {
		mb += (double)sh.chains[i].w * sh.chains[i].h * 4 * sh.chains[i].count / (1 << 20);
	}
	sh.restore_ns = sh_mono() + SH_RESTORE_MS * SH_MS;
	logmsg("shell: %d swapchains, %.0f MiB, in %.2f s", sh.nchains, mb, (double)(sh_mono() - t0) / 1e9);

	const char *e = getenv("PSL_SPACED_ENVIRONMENT");
	bool small = e && !strcmp(e, "1");
	sh_around.can = g.view ? "yes" : !sp.have_around ? "no" : g.vk.cpu && !small ? "cpu" : "yes";
	su_init(&sh_around.su, small ? 1024 : 4096);
	sh.core.cfg.mr = g.blend_mode == XR_ENVIRONMENT_BLEND_MODE_ALPHA_BLEND;
	logmsg("shell: pictures of other surroundings: %s", sh_around.can);
}

static int
sh_chain_area(const struct sh_chain *c)
{
	return c->w * c->h;
}

// Whether the picture of its owner is needed. The dock is only away for a while, and nothing else is as wide.
static bool
sh_chain_busy(const struct sh_chain *c)
{
	const struct sc_node *n = c->owner >= 0 && c->owner < SC_MAX_NODES ? &sh.core.nodes[c->owner] : NULL;
	return c->owner >= SC_MAX_NODES || (n && (n->visible || n->kind == SC_DOCK || mo_leaving(&sh.motion, c->owner)));
}

static int
sh_chain_find(int w, int h, bool window) // the smallest one that is large enough, -1: none
{
	int best = -1;
	for (int i = 0; i < sh.nchains; i++) {
		const struct sh_chain *c = &sh.chains[i], *b = best >= 0 ? &sh.chains[best] : NULL;
		if (c->window != window || c->w < w || c->h < h || sh_chain_busy(c)) {
			continue;
		}
		// Of equal ones rather one without a picture than one whose picture would have to be uploaded again.
		if (!b || sh_chain_area(c) < sh_chain_area(b) || (sh_chain_area(c) == sh_chain_area(b) && c->owner < 0 && b->owner >= 0)) {
			best = i;
		}
	}
	return best;
}

static void
sh_chain_leave(int n)
{
	if (sh.nodes[n].chain >= 0) {
		sh.chains[sh.nodes[n].chain].owner = -1;
		sh.nodes[n].chain = -1;
	}
	sh.nodes[n].dirty = true;
}

// Ghosts (3.11): the picture of a node that goes away stays until it has faded out.
static void
sh_ghost_end(int k)
{
	if (sh.ghosts[k].chain >= 0) {
		sh.chains[sh.ghosts[k].chain].owner = -1;
		sh.ghosts[k].chain = -1;
	}
}

static void
sh_ghost_make(int n) // before the node is removed
{
	struct sh_node *s = &sh.nodes[n];
	int k = mo_keep(&sh.motion, &sh.core, n);
	if (k < 0) {
		return;
	}
	sh_ghost_end(k); // that number may have belonged to another one until now
	sh.ghosts[k] = (struct sh_ghost){.chain = s->uploads ? s->chain : -1, .pw = s->pw, .ph = s->ph};
	if (sh.ghosts[k].chain >= 0) {
		sh.chains[s->chain].owner = SC_MAX_NODES + k;
		s->chain = -1;
	}
}

static int
sh_round_up(int v, int step)
{
	return (v + step - 1) / step * step;
}

// Sees to it that a node has a swapchain that is large enough. false: there is none for it now.
static bool
sh_chain_get(int n, int w, int h)
{
	struct sh_node *s = &sh.nodes[n];
	if (s->chain >= 0 && sh.chains[s->chain].w >= w && sh.chains[s->chain].h >= h) {
		return true;
	}
	bool window = sh_is_window(n);
	int i = sh_chain_find(w, h, window);
	if (i < 0) {
		if (sh.chain_made || sh_mono() < sh.chain_retry_ns) { // it takes time, so one in a frame has to do
			return false;
		}
		sh.chain_made = true;
		int cw = sh_round_up(w, 256), ch = sh_round_up(h, 128);
		if (window) { // a program may have made its window larger than anybody can pull it
			const bool large = sh_large(w, h);
			cw = large ? (w > SH_LARGE_W ? w : SH_LARGE_W) : SC_MIN_W;
			ch = large ? (h > SH_LARGE_H ? h : SH_LARGE_H) : SC_MIN_H;
		}
		i = sh_chain_add(cw, ch, window);
		logmsg("shell: %s for %s: a swapchain of %dx%d while frames are made", i < 0 ? "failed" : "made", sh.core.nodes[n].id, cw, ch);
		if (i < 0) {
			sh.chain_retry_ns = sh_mono() + SH_CHAIN_RETRY_MS * SH_MS;
			return false;
		}
	}
	struct sh_chain *c = &sh.chains[i];
	if (c->owner >= 0) { // a node: ghosts keep theirs
		sh_chain_leave(c->owner);
	}
	sh_chain_leave(n);
	c->owner = n;
	s->chain = i;
	return true;
}

// A part of the picture has changed, or all of it (NULL).
static void
sh_damage(int n, const struct sh_rect *r)
{
	struct sh_node *s = &sh.nodes[n];
	s->dirty = true;
	if (s->chain < 0) {
		return;
	}
	struct sh_chain *c = &sh.chains[s->chain];
	// With the rim, and where there is room one more column and row behind it: the runtime filters a little beyond the
	// rectangle it shows.
	const struct sh_rect all = {-SH_RIM, -SH_RIM, (s->pw < c->w ? s->pw + 1 : c->w) + SH_RIM,
	                            (s->ph < c->h ? s->ph + 1 : c->h) + SH_RIM};
	for (uint32_t i = 0; i < c->count; i++) {
		c->stale[i] = r ? sh_union(c->stale[i], *r) : all;
	}
}

/*
 * Pictures: uploads.
 */

static uint32_t
sh_convert(uint32_t p) // 8.4: a premultiplied pixel, B G R A in memory
{
	const uint8_t *t = sh.blend[p >> 24];
	return (p & 0xff000000u) | (uint32_t)t[p >> 16 & 255] << 16 | (uint32_t)t[p >> 8 & 255] << 8 | t[p & 255];
}

static uint32_t
sh_cover(uint32_t p, uint32_t a) // an opaque pixel of which a / 255 is inside the shape
{
	uint32_t r = ((p >> 16 & 255) * a + 127) / 255, gr = ((p >> 8 & 255) * a + 127) / 255, b = ((p & 255) * a + 127) / 255;
	return sh_convert(a << 24 | r << 16 | gr << 8 | b);
}

// One row of the picture of a window: opaque, with the round corners cut out.
static void
sh_window_row(const struct sh_window *win, int y, uint32_t *d)
{
	const struct window *w = win->w;
	const uint32_t *s = (const uint32_t *)(const void *)w->pixels + (size_t)y * w->pix_w;
	int width = (int)w->pix_w, height = (int)w->pix_h, edge = y < height - 1 - y ? y : height - 1 - y;
	for (int x = 0; x < width; x++) {
		d[x] = s[x] | 0xff000000u; // the byte is undefined in XRGB8888
	}
	for (int x = 0; edge < SH_CORNER && x < SH_CORNER && x < width - 1 - x; x++) {
		uint32_t a = sh.corner[edge][x];
		d[x] = sh_cover(d[x], a);
		d[width - 1 - x] = sh_cover(d[width - 1 - x], a);
	}
}

static uint32_t *
sh_staging(int w, int h) // enough for a picture of this size and its rim
{
	size_t need = (size_t)(w + 2 * SH_RIM) * (size_t)(h + 2 * SH_RIM) * 4;
	if (sh.staging.size < need) {
		staging_destroy(&sh.staging);
		staging_create(&sh.staging, need);
	}
	return (uint32_t *)(void *)sh.staging.map;
}

static VkBufferImageCopy
sh_copy(struct sh_rect r) // where the staging memory goes
{
	return (VkBufferImageCopy){.imageSubresource = {VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1},
	                           .imageOffset = {r.x0 + SH_RIM, r.y0 + SH_RIM, 0},
	                           .imageExtent = {(uint32_t)(r.x1 - r.x0), (uint32_t)(r.y1 - r.y0), 1}};
}

static void
sh_ordered(uint32_t *px, size_t n) // B G R A in memory: the order of the format of the swapchains
{
	for (size_t i = 0; !g.format_bgra && i < n; i++) {
		px[i] = (px[i] & 0xff00ff00u) | (px[i] >> 16 & 255) | (px[i] & 255) << 16;
	}
}

// Fills the staging memory with a part of the picture of a node; what is outside of it is transparent.
static void
sh_stage(int n, struct sh_rect r, uint32_t *to)
{
	const struct sh_node *s = &sh.nodes[n];
	int x0 = r.x0 > 0 ? r.x0 : 0, x1 = r.x1 < s->pw ? r.x1 : s->pw;
	size_t width = (size_t)(r.x1 - r.x0), left = (size_t)(x0 - r.x0), w = (size_t)(x1 - x0);
	for (int y = r.y0; y < r.y1; y++, to += width) {
		uint32_t *d = to + left;
		if (y < 0 || y >= s->ph) {
			memset(to, 0, width * 4);
			continue;
		}
		if (sh_is_window(n)) {
			sh_window_row(&s->win, y, d); // windows always change as a whole
		} else {
			memcpy(d, s->panel.px + (size_t)y * (size_t)s->pw + x0, w * 4);
		}
		sh_ordered(d, w);
		memset(to, 0, left * 4);
		memset(d + w, 0, (width - left - w) * 4);
	}
}

// Brings the picture of a node into its swapchain; w, h: its size.
static bool
sh_upload(int n, int w, int h)
{
	struct sh_node *s = &sh.nodes[n];
	bool other = s->chain < 0 || s->pw != w || s->ph != h;
	if (!sh_chain_get(n, w, h)) {
		return false;
	}
	s->pw = w;
	s->ph = h;
	if (other || sh_is_window(n)) {
		sh_damage(n, NULL);
	}
	if (!s->dirty) {
		return true;
	}
	struct sh_chain *c = &sh.chains[s->chain];
	uint32_t i = swapchain_acquire(c->handle);
	VkBufferImageCopy region = sh_copy(c->stale[i]);
	sh_stage(n, c->stale[i], sh_staging(c->w, c->h));
	swapchain_write(c->handle, c->images[i], &sh.staging, &region);
	c->stale[i] = (struct sh_rect){0};
	s->dirty = false;
	s->uploads++;
	return true;
}

/*
 * What is around the user (6.6): the picture in a swapchain with a single image, and the ring in which it ends in a small one.
 * The flat view has neither of them, it draws sh_surroundings() itself.
 */

#define SH_AROUND_ROWS 256 // are uploaded in one frame: 4 MB
_Static_assert(SH_RIM == 1, "su_row() makes a rim of one pixel");

#define SH_AROUND_KEEP 60 // seconds: who switches it off and on again, or goes back to the last one, does not wait
#define SH_AROUND_LATE 0.3 // seconds: until then nobody notices the wait

static bool
sh_moves(void) // 3.11
{
	return sh.moves && (g.view || sp.have_fade);
}

static void
sh_tell_late(void) // 8.3
{
	if (sh.greeted) {
		sm_int(sh_msg("surroundings"), "ready", !sh_around.late);
		sh_send();
	}
}

// After the step of the rules.
static void
sh_around_step(bool still)
{
	const struct sc *c = &sh.core;
	const bool can = !strcmp(sh_around.can, "yes");
	const struct su_want want = {
	    .t = c->t,
	    .still = still,
	    .moves = sh_moves(),
	    .scenery = can ? sh_around.scenery : -1,
	    .v = sc_immersion_drawn(c),
	    .yaw = c->front * SU_PI / 180,
	    .room = c->room,
	    .keep = can ? SH_AROUND_KEEP : 0,
	};
	unsigned number;
	if (g.view && su_fresh(&sh_around.su, &number)) {
		su_loaded(&sh_around.su);
	}
	su_step(&sh_around.su, &want);
	if (su_ready(&sh_around.su, want.scenery)) {
		sh_around.ready_t = c->t;
	}
	if ((c->t - sh_around.ready_t > SH_AROUND_LATE) != sh_around.late) {
		sh_around.late = !sh_around.late;
		sh_tell_late();
	}
}

// What is seen of it in this frame, for others who draw it. surround.h says how long its pixels are there.
static struct su_view
sh_surroundings(void)
{
	return sh_around.su.view;
}

// Rows y0 ... y1 - 1 of an image. top: the row of the picture that is in its first one; open: 0, or where the ring ends.
static void
sh_around_write(const struct sh_chain *c, uint32_t image, const uint32_t *px, int top, int open, int y0, int y1)
{
	const int wide = c->w + 2 * SH_RIM;
	uint32_t *to = sh_staging(c->w, y1 - y0);
	for (int y = y0; y < y1; y++, to += wide) {
		su_row(&sh_around.su, px, top + y, open, to);
		sh_ordered(to, (size_t)wide);
	}
	VkBufferImageCopy region = sh_copy((struct sh_rect){-SH_RIM, y0, c->w + SH_RIM, y1});
	swapchain_copy(c->images[image], &sh.staging, &region);
}

static void
sh_scene_free(struct sh_scene *e)
{
	if (e->c.handle != XR_NULL_HANDLE) {
		swapchain_destroy(e->c.handle);
	}
	*e = (struct sh_scene){0};
}

static bool
sh_scene_make(struct sh_scene *e, unsigned number)
{
	const struct su *s = &sh_around.su;
	struct sh_chain *ring = &sh_around.ring;
	if ((ring->handle == XR_NULL_HANDLE && !sh_chain_make(ring, s->w, s->edge, false)) || !sh_chain_make(&e->c, s->w, s->h, true)) {
		return false;
	}
	swapchain_acquire(e->c.handle);
	e->number = number;
	e->rows = -SH_RIM;
	return true;
}

// Every picture gets a swapchain. It is written in the course of several frames, before the picture is shown.
static void
sh_around_load(void)
{
	struct su *s = &sh_around.su;
	struct sh_scene *inside = &sh_around.inside, *next = &sh_around.next;
	const unsigned shown = su_number(s), other = su_next(s);
	if (inside->number != shown && (inside->number == other || next->number == shown)) { // one in place of the other
		const struct sh_scene was = *inside;
		*inside = *next;
		*next = was;
	}
	if (inside->number != shown) {
		sh_scene_free(inside);
	}
	if (next->number != other) {
		sh_scene_free(next);
	}
	unsigned number;
	const uint32_t *px = su_fresh(s, &number);
	if (!px) {
		return;
	}
	if (next->number != number && !sh_scene_make(next, number)) {
		sh_around.can = "no"; // no memory: from now on as without it
		return;
	}
	const int from = next->rows, to = from + SH_AROUND_ROWS < s->h + SH_RIM ? from + SH_AROUND_ROWS : s->h + SH_RIM;
	sh_around_write(&next->c, 0, px, 0, 0, from, to);
	next->rows = to;
	if (to == s->h + SH_RIM) {
		swapchain_release(next->c.handle);
		su_loaded(s);
	}
}

static void
sh_around_ring(void)
{
	const struct su_view v = sh_surroundings();
	const struct sh_chain *c = &sh_around.ring;
	struct su_part inside, ring;
	if (!v.px) {
		return;
	}
	su_parts(&v, &inside, &ring);
	if (ring.y0 < ring.y1 && (sh_around.ring_number != sh_around.inside.number || sh_around.ring_open != ring.y1)) {
		uint32_t i = swapchain_acquire(c->handle);
		sh_around_write(c, i, v.px, ring.y0, ring.y1, -SH_RIM, ring.y1 - ring.y0 + SH_RIM);
		swapchain_release(c->handle);
		sh_around.ring_number = sh_around.inside.number;
		sh_around.ring_open = ring.y1;
	}
}

// Its layers, first to last. Returns how many there are.
static uint32_t
sh_around_layers(const XrCompositionLayerBaseHeader **out)
{
	const struct su_view v = sh_surroundings();
	struct su_part part[2];
	double q[4];
	uint32_t count = 0;
	if (!v.px) {
		return 0;
	}
	su_parts(&v, &part[0], &part[1]);
	su_turn(v.yaw, q);
	sh_around.scale = (XrCompositionLayerColorScaleBiasKHR){.type = XR_TYPE_COMPOSITION_LAYER_COLOR_SCALE_BIAS_KHR,
	                                                        .colorScale = {1, 1, 1, (float)v.a}};
	for (int i = 0; i < 2; i++) {
		XrCompositionLayerEquirect2KHR *l = &sh_around.layers[i];
		if (part[i].y0 == part[i].y1) {
			continue;
		}
		*l = (XrCompositionLayerEquirect2KHR){
		    .type = XR_TYPE_COMPOSITION_LAYER_EQUIRECT2_KHR,
		    .next = v.a < 1 ? &sh_around.scale : NULL,
		    .layerFlags = i > 0 || v.a < 1 ? XR_COMPOSITION_LAYER_BLEND_TEXTURE_SOURCE_ALPHA_BIT : 0,
		    .space = g.stage_space,
		    .eyeVisibility = XR_EYE_VISIBILITY_BOTH,
		    .subImage = {.swapchain = i ? sh_around.ring.handle : sh_around.inside.c.handle,
		                 .imageRect = {{SH_RIM, SH_RIM}, {v.w, part[i].y1 - part[i].y0}}},
		    .pose = {.orientation = {(float)q[0], (float)q[1], (float)q[2], (float)q[3]}},
		    .radius = 0, // infinitely far away
		    .centralHorizontalAngle = (float)(2 * SU_PI),
		    .upperVerticalAngle = (float)part[i].upper,
		    .lowerVerticalAngle = (float)part[i].lower,
		};
		out[count++] = (const XrCompositionLayerBaseHeader *)l;
	}
	return count;
}

/*
 * Panels: nodes that psl-shell draws (8.2).
 */

static void
sh_canvas_drop(struct sh_canvas *cv)
{
	if (cv->fd >= 0) {
		close(cv->fd);
	}
	*cv = (struct sh_canvas){.fd = -1};
}

static void
sh_node_reset(int n)
{
	struct sh_node *s = &sh.nodes[n];
	memset(s, 0, sizeof(*s));
	s->chain = s->panel.on.fd = s->panel.next.fd = -1;
}

static void
sh_node_clear(int n)
{
	struct sh_panel *p = &sh.nodes[n].panel;
	sh_chain_leave(n);
	sh_canvas_drop(&p->on);
	sh_canvas_drop(&p->next);
	free(p->px);
	sh_node_reset(n);
}

// Attaches the panels that have waited for this node, or that hung on it when it was here before.
static void
sh_attach_to(int parent)
{
	for (int n = 0; n < SC_MAX_NODES; n++) {
		const struct sh_panel *p = &sh.nodes[n].panel;
		if (sh_is_panel(n) && p->parent[0] && !strcmp(p->parent, sh.core.nodes[parent].id)) {
			sc_node_attach(&sh.core, n, parent, p->ax, p->ay, p->align, p->lift);
		}
	}
}

static int
sh_panel_add(const char *id, enum sc_kind kind) // -1: no room
{
	int panels = 0;
	for (int n = 0; n < SC_MAX_NODES; n++) {
		panels += sh_is_panel(n);
	}
	int n = panels < SH_MAX_PANELS ? sc_node_add(&sh.core, id, kind) : -1;
	if (n >= 0) {
		sh_attach_to(n);
	}
	return n;
}

static void
sh_panel_remove(int n)
{
	sh_ghost_make(n);
	sc_node_remove(&sh.core, n);
	sh_drain();
	sh_node_clear(n);
}

// Names go into messages, into the events file and into the answers of commands.
static bool
sh_id_ok(const char *id)
{
	size_t len = strlen(id);
	if (len == 0 || len >= SC_NAME) {
		return false;
	}
	for (const char *p = id; *p; p++) {
		if (*p <= ' ' || *p > '~' || *p == '"' || *p == '\\') {
			return false;
		}
	}
	return true;
}

// The node a message is about. window: it has to be one, or must not be one.
static int
sh_node_of(const struct sm_msg *m, bool window) // -1: psl-shell has been told what is wrong
{
	const char *id = sm_get_or(m, "id", "");
	int n = sc_node_find(&sh.core, id);
	if (window ? sh_is_window(n) : sh_is_panel(n)) {
		return n;
	}
	sh_error("%s: there is no %s %.40s", m->verb, window ? "window" : "panel", id);
	return -1;
}

static int
sh_from(const struct sm_msg *m) // -1: not given, or gone
{
	const char *from = sm_get(m, "from");
	return from ? sc_node_find(&sh.core, from) : -1;
}

// Memory that another process gives us can become shorter at any time. It is only read with pread(), never mapped:
// a file that is too short is an error then, and not a signal.
static bool
sh_canvas_ok(const struct sh_canvas *cv)
{
	struct stat st;
	return cv->fd >= 0 && fcntl(cv->fd, F_GET_SEALS) >= 0 && fstat(cv->fd, &st) == 0 &&
	       st.st_size >= (off_t)cv->pw * cv->ph * 4;
}

static void
sh_on_panel(const struct sm_msg *m)
{
	const char *id = sm_get_or(m, "id", "");
	int kind = sc_kind_from_name(sm_get_or(m, "kind", "")), scale = sm_int_or(m, "scale", 1);
	if (!sh_id_ok(id) || kind < 0 || kind == SC_WINDOW) {
		sh_error("panel: bad id or kind");
		return;
	}
	struct sh_canvas cv = {.fd = sh.in_fd, .w = sm_num_or(m, "w", 0), .h = sm_num_or(m, "h", 0)};
	if (scale < 1 || scale > SH_MAX_SCALE || !(cv.w * scale >= 1 && cv.h * scale >= 1) || cv.w * scale > SH_MAX_SIDE ||
	    cv.h * scale > SH_MAX_SIDE) {
		sh_error("panel: bad size of %s", id);
		return;
	}
	cv.pw = (int)lround(cv.w * scale);
	cv.ph = (int)lround(cv.h * scale);
	if (!sh_canvas_ok(&cv)) {
		sh_error("panel: %s came without a memfd of %dx%d pixels", id, cv.pw, cv.ph);
		return;
	}
	int n = sc_node_find(&sh.core, id);
	if (n >= 0 && (int)sh.core.nodes[n].kind != kind) {
		sh_error("panel: %s is a %s", id, sc_kind_name(sh.core.nodes[n].kind));
		return;
	}
	n = n >= 0 ? n : sh_panel_add(id, (enum sc_kind)kind);
	if (n < 0) {
		sh_error("panel: no room for %s", id);
		return;
	}
	struct sh_panel *p = &sh.nodes[n].panel;
	sh_canvas_drop(&p->next);
	p->next = cv;
	p->nregions = -1;
	sh.in_fd = -1;
}

static bool
sh_region_parse(const char *text, struct sc_region *r) // NAME:KIND:X,Y,W,H; the name may contain colons
{
	char s[256], junk;
	if (strlen(text) >= sizeof(s)) {
		return false;
	}
	strcpy(s, text);
	char *box = strrchr(s, ':');
	if (box) {
		*box++ = 0;
	}
	char *kind = box ? strrchr(s, ':') : NULL;
	if (!kind) {
		return false;
	}
	*kind++ = 0;
	int k = sc_region_kind_from_name(kind);
	if (!s[0] || strlen(s) >= sizeof(r->name) || k < 0 || sscanf(box, "%lf,%lf,%lf,%lf%c", &r->x, &r->y, &r->w, &r->h, &junk) != 4) {
		return false;
	}
	strcpy(r->name, s);
	r->kind = (enum sc_region_kind)k;
	return fabs(r->x) <= SH_MAX_SIDE && fabs(r->y) <= SH_MAX_SIDE && r->w >= 0 && r->w <= SH_MAX_SIDE && r->h >= 0 &&
	       r->h <= SH_MAX_SIDE;
}

static void
sh_on_regions(const struct sm_msg *m)
{
	static struct sc_region all[SC_MAX_REGIONS];
	int n = sh_node_of(m, false), count = 0;
	if (n < 0) {
		return;
	}
	for (int i = 0; i < m->n; i++) {
		if (strcmp(m->pair[i].key, "r")) {
			continue;
		}
		if (count >= SC_MAX_REGIONS || !sh_region_parse(m->pair[i].value, &all[count])) {
			sh_error("regions: too many for %s, or not NAME:KIND:X,Y,W,H", sh.core.nodes[n].id);
			return;
		}
		count++;
	}
	struct sh_panel *p = &sh.nodes[n].panel;
	if (p->next.fd >= 0) { // they belong to the canvas that is not shown yet
		memcpy(p->regions, all, sizeof(all));
		p->nregions = count;
	} else {
		sc_node_regions(&sh.core, n, all, count);
	}
}

static bool
sh_canvas_read(int n, struct sh_rect r)
{
	static uint32_t *rows;
	static size_t rows_size;
	const struct sh_canvas *cv = &sh.nodes[n].panel.on;
	size_t stride = (size_t)cv->pw * 4, size = stride * (size_t)(r.y1 - r.y0);
	if (size > rows_size) {
		free(rows);
		rows = malloc(size);
		rows_size = rows ? size : 0;
	}
	for (size_t got = 0; got < size;) {
		ssize_t k = pread(cv->fd, (uint8_t *)rows + got, size - got, (off_t)((size_t)r.y0 * stride + got));
		if (k <= 0 && !(k < 0 && errno == EINTR)) {
			return false;
		}
		got += k > 0 ? (size_t)k : 0;
	}
	for (int y = r.y0; rows && y < r.y1; y++) {
		const uint32_t *s = rows + (size_t)(y - r.y0) * (size_t)cv->pw;
		uint32_t *d = sh.nodes[n].panel.px + (size_t)y * (size_t)cv->pw;
		for (int x = r.x0; x < r.x1; x++) {
			d[x] = sh_convert(s[x]);
		}
	}
	return rows != NULL;
}

// The first commit of a new canvas: it takes the place of the old one, together with its size and its regions.
static bool
sh_canvas_take(int n)
{
	struct sh_panel *p = &sh.nodes[n].panel;
	uint32_t *px = calloc((size_t)p->next.pw * (size_t)p->next.ph, 4);
	if (!px) {
		return false;
	}
	free(p->px);
	p->px = px;
	sh_canvas_drop(&p->on);
	p->on = p->next;
	p->next.fd = -1;
	sh_chain_leave(n); // the picture in the swapchain has another size
	sc_node_size(&sh.core, n, p->on.w, p->on.h);
	if (p->nregions >= 0) {
		sc_node_regions(&sh.core, n, p->regions, p->nregions);
	}
	return true;
}

// Takes over what psl-shell has drawn. false: there is nothing to take
static bool
sh_canvas_commit(int n, const struct sm_msg *m)
{
	struct sh_panel *p = &sh.nodes[n].panel;
	bool fresh = p->next.fd >= 0;
	if (fresh ? !sh_canvas_take(n) : p->on.fd < 0) {
		return false;
	}
	double x = sm_num_or(m, "x", 0), y = sm_num_or(m, "y", 0), w = sm_num_or(m, "w", p->on.pw), h = sm_num_or(m, "h", p->on.ph);
	struct sh_rect r = {0, 0, p->on.pw, p->on.ph};
	if (!fresh) {
		r = (struct sh_rect){(int)fmax(0, fmin(x, r.x1)), (int)fmax(0, fmin(y, r.y1)), (int)fmax(0, fmin(x + w, r.x1)),
		                     (int)fmax(0, fmin(y + h, r.y1))};
	}
	if (r.x0 < r.x1 && r.y0 < r.y1) {
		if (!sh_canvas_read(n, r)) {
			return false;
		}
		sh_damage(n, &r);
	}
	p->commits++;
	return true;
}

static void
sh_on_commit(const struct sm_msg *m)
{
	int n = sh_node_of(m, false);
	if (n < 0) {
		return;
	}
	struct sh_panel *p = &sh.nodes[n].panel;
	if (!sh_canvas_commit(n, m)) {
		sh_error("commit: the memory of %s is missing or too small", sh.core.nodes[n].id);
	}
	struct sm_out *o = sh_msg("done"); // in any case: psl-shell waits for it before it draws again
	sm_str(o, "id", sh.core.nodes[n].id);
	sm_str(o, "n", sm_get_or(m, "n", "0"));
	sh_send();
	if (p->show && p->on.fd >= 0) {
		p->show = false;
		sc_show(&sh.core, n, sc_node_find(&sh.core, p->from));
	}
}

static void
sh_on_attach(const struct sm_msg *m)
{
	int n = sh_node_of(m, false);
	if (n < 0) {
		return;
	}
	struct sh_panel *p = &sh.nodes[n].panel;
	const char *parent = sm_get_or(m, "parent", "");
	if (!sc_kind_attached(sh.core.nodes[n].kind) || !sh_id_ok(parent)) {
		sh_error("attach: %s cannot be attached to %.40s", sh.core.nodes[n].id, parent);
		return;
	}
	snprintf(p->parent, sizeof(p->parent), "%s", parent);
	p->ax = sm_num_or(m, "x", 0);
	p->ay = sm_num_or(m, "y", 0);
	p->align = strcmp(sm_get_or(m, "align", "below"), "above") ? SC_BELOW : SC_ABOVE;
	p->lift = sm_num_or(m, "lift", 0);
	sc_node_attach(&sh.core, n, sc_node_find(&sh.core, parent), p->ax, p->ay, p->align, p->lift);
}

static void
sh_on_show(const struct sm_msg *m)
{
	int n = sh_node_of(m, false);
	if (n < 0) {
		return;
	}
	struct sh_panel *p = &sh.nodes[n].panel;
	sc_toast_always(&sh.core, n, sm_int_or(m, "always", 0) == 1);
	if (p->on.fd >= 0) {
		sc_show(&sh.core, n, sh_from(m));
	} else { // there is nothing to look at yet
		p->show = true;
		snprintf(p->from, sizeof(p->from), "%s", sm_get_or(m, "from", ""));
	}
}

static void
sh_on_hide(const struct sm_msg *m)
{
	int n = sh_node_of(m, false);
	if (n < 0) {
		return;
	}
	sh.nodes[n].panel.show = false;
	if (sm_int_or(m, "now", 0) == 1) {
		sc_hide_now(&sh.core, n);
	} else {
		sc_hide(&sh.core, n);
	}
}

static void
sh_on_drop(const struct sm_msg *m)
{
	int n = sh_node_of(m, false);
	if (n >= 0) {
		sh_panel_remove(n);
	}
}

#include "state.h"

/*
 * The other messages of psl-shell.
 */

// The number of a space (3.12). 0, after an error: it is none
static int
sh_space_of(const struct sm_msg *m, const char *key, int otherwise)
{
	int id = sm_get(m, key) ? sm_int_or(m, key, 0) : otherwise;
	if (id >= 1 && id <= SC_MAX_SPACE) {
		return id;
	}
	sh_error("%s: the numbers of the spaces go from 1 to %d", m->verb, SC_MAX_SPACE);
	return 0;
}

static int
sh_expected(const char *id) // its place in the list, -1: nobody has said anything about this window
{
	for (int i = 0; i < SH_EXPECTED; i++) {
		if (!strcmp(sh.expected[i].id, id)) {
			return i;
		}
	}
	return -1;
}

static void
sh_on_expect(const struct sm_msg *m)
{
	const char *id = sm_get_or(m, "id", "");
	if (!id_ok(id)) {
		sh_error("expect: bad id");
		return;
	}
	int space = sh_space_of(m, "space", sh.core.space);
	if (space == 0) {
		return;
	}
	// A menu will be gone when the window comes up. What it belongs to is as good.
	int from = sh_from(m);
	while (from >= 0 && sc_kind_attached(sh.core.nodes[from].kind)) {
		from = sh.core.nodes[from].parent;
	}
	int i = sh_expected(id); // the same again: that one has not come up
	i = i >= 0 ? i : sh.nexpected++ % SH_EXPECTED;
	snprintf(sh.expected[i].id, sizeof(sh.expected[i].id), "%s", id);
	snprintf(sh.expected[i].from, sizeof(sh.expected[i].from), "%s", from >= 0 ? sh.core.nodes[from].id : "");
	sh.expected[i].space = space;
}

// Gives a new window the space it was opened for, and tells from where. -1: nobody has said it
static int
sh_expected_from(int n)
{
	int i = sh_expected(sh.core.nodes[n].id);
	if (i < 0) {
		return -1;
	}
	sh.expected[i].id[0] = 0;
	sc_window_space(&sh.core, n, sh.expected[i].space);
	return sc_node_find(&sh.core, sh.expected[i].from);
}

static void
sh_on_space(const struct sm_msg *m) // 3.12
{
	int id = sh_space_of(m, "id", 0), before = sh.core.space;
	if (id != 0 && sh.named) {
		sc_space(&sh.core, id);
	} else if (id != 0) { // where the user is has had no number until now
		sh.named = true;
		sc_space_name(&sh.core, id);
		for (int i = 0; i < SH_EXPECTED; i++) {
			sh.expected[i].space = sh.expected[i].space == before ? id : sh.expected[i].space;
		}
	}
}

static void
sh_on_law(int n, const char *name, const char *in) // 4.5
{
	static const char *const names[] = {[SH_LAW_NONE] = "none", [SH_LAW_GTK3] = "gtk3", [SH_LAW_NETSURF] = "netsurf"};
	double d[4] = {0};
	int end = 0;
	if (in[0] && (sscanf(in, "%lf,%lf,%lf,%lf%n", &d[0], &d[1], &d[2], &d[3], &end) != 4 || in[end] || !(d[2] > 0 && d[3] > 0))) {
		sh_error("win: %.40s is not x,y,w,h of a dialog", in);
		return;
	}
	for (size_t i = 0; i < sizeof(names) / sizeof(names[0]); i++) {
		if (!strcmp(name, names[i])) {
			sh.nodes[n].win.law = (enum sh_law)i;
			memcpy(sh.nodes[n].win.dialog, d, sizeof(d));
			return;
		}
	}
	sh_error("win: %.40s is not one of none, gtk3, netsurf", name);
}

static void
sh_on_win(const struct sm_msg *m)
{
	int n = sh_node_of(m, true), from = sh_from(m);
	const char *what = sm_get_or(m, "do", "");
	if (n < 0) {
		return;
	}
	struct sc *c = &sh.core;
	int with = sc_node_find(c, sm_get_or(m, "with", ""));
	if (!strcmp(what, "raise") || !strcmp(what, "restore")) {
		sc_window_raise(c, n, from);
	} else if (!strcmp(what, "min")) {
		sc_window_min(c, n, true);
	} else if (!strcmp(what, "lock") || !strcmp(what, "unlock")) {
		sc_window_lock(c, n, what[0] == 'l');
	} else if (!strcmp(what, "fixed")) {
		sc_window_one_size(c, n);
	} else if (!strcmp(what, "only")) {
		sc_window_only(c, n);
	} else if (!strcmp(what, "unonly")) {
		sc_window_only(c, -1);
	} else if (!strcmp(what, "vacant")) {
		sh.nodes[n].win.vacant = true;
	} else if (!strcmp(what, "scroll")) {
		sh_on_law(n, sm_get_or(m, "law", ""), sm_get_or(m, "in", ""));
	} else if (!strcmp(what, "space")) {
		int space = sh_space_of(m, "space", 0);
		space == c->space ? sc_window_fetch(c, n, from) : sc_window_space(c, n, space);
	} else if (!strcmp(what, "join") && sc_can_join(c, n, with)) {
		sc_window_join(c, n, with);
	} else if (!strcmp(what, "join")) { // it may have been possible when psl-shell asked for it
		logmsg("shell: %s and %.40s do not go together", c->nodes[n].id, sm_get_or(m, "with", ""));
	} else if (!strcmp(what, "split")) {
		sc_window_split(c, n);
	} else if (!strcmp(what, "stack") || !strcmp(what, "row")) {
		sc_window_stack(c, n, what[0] == 's');
	} else {
		sh_error("win: %.40s is not one of raise, min, restore, lock, unlock, fixed, only, unonly, vacant, scroll, space, join, split, stack, row", what);
	}
}

// Six numbers with commas between them (4.6); nothing at all: the eyes are not corrected. false: something else
static bool
sh_eyes_parse(const char *text, double out[6])
{
	double v[6] = {0};
	int end = 0;
	if (text[0] && (sscanf(text, "%lf,%lf,%lf,%lf,%lf,%lf%n", &v[0], &v[1], &v[2], &v[3], &v[4], &v[5], &end) != 6 || text[end])) {
		return false;
	}
	for (int i = 0; i < 6; i++) {
		if (!(fabs(v[i]) <= (i % 3 ? 0.35 : 15))) { // more than that is no result of a calibration
			return false;
		}
	}
	memcpy(out, v, sizeof(v));
	return true;
}

static void
sh_on_set(const struct sm_msg *m)
{
	static const struct
	{
		const char *name;
		double close, open; // 5.1
	} pinch[] = {{"light", 0.025, 0.040}, {"standard", 0.015, 0.030}, {"firm", 0.010, 0.022}};
	static const struct
	{
		const char *name;
		double k; // 2.2
	} size[] = {{"large", 0.839}, {"medium", 0.943}, {"small", 1.0}};
	struct sc_config *cfg = &sh.core.cfg;
	const char *v = sm_get_or(m, "pointing", "");
	if (!strcmp(v, "eyes") || !strcmp(v, "head")) {
		cfg->pointing = v[0] == 'e' ? SC_POINT_EYES : SC_POINT_HEAD;
	}
	for (int i = 0; i < 3; i++) {
		if (!strcmp(sm_get_or(m, "pinch", ""), pinch[i].name)) {
			cfg->pinch_close_m = pinch[i].close;
			cfg->pinch_open_m = pinch[i].open;
		}
		if (!strcmp(sm_get_or(m, "window_size", ""), size[i].name)) {
			sc_set_window_k(&sh.core, size[i].k); // at once: in a replay that stands still there is no next step
		}
	}
	v = sm_get_or(m, "motion", "");
	if (!strcmp(v, "0") || !strcmp(v, "1")) {
		sh.moves = v[0] == '1';
	}
	sm_get_num(m, "keyboard_distance", &cfg->keyboard_d);
	v = sm_get_or(m, "physical_keyboard", "");
	if (!strcmp(v, "0") || !strcmp(v, "1")) {
		cfg->typing = v[0] == '1';
	}
	v = sm_get_or(m, "environment", "");
	if (!strcmp(v, "none") || env_find(v) >= 0) {
		sh_around.scenery = env_find(v);
		sc_set_scenery(&sh.core, sh_around.scenery >= 0);
	}
	v = sm_get(m, "eyes");
	if (v) {
		sh_eyes_parse(v, sh.eyes);
	}
	int after = sm_int_or(m, "lock_after", -2);
	if (after >= -1) {
		sh.watch.lock_after = after;
		sh_mode_save();
	}
}

static void
sh_on_mode(const struct sm_msg *m) // 6.8
{
	const char *name = sm_get_or(m, "name", ""), *from = sm_get(m, "from");
	int mode = sc_mode_from_name(name), is = (int)sh.watch.mode;
	bool late = from && sc_mode_from_name(from) != is; // it did not know yet that the headset is locked
	if (mode < 0) {
		sh_error("mode: %.40s is not one of open, shut, setup", name);
	} else if (late || (sh.watch.said && is == mode)) {
		sh_tell_mode(); // in any case, so that psl-shell knows when it counts
	} else {
		sh_mode_to((enum sc_mode)mode);
	}
}

// 4.6: the points for the eyes, and what comes of them.
static void
sh_on_eyes(const struct sm_msg *m)
{
	struct sc *c = &sh.core;
	const char *what = sm_get_or(m, "do", "");
	if (!strcmp(what, "look")) {
		int n = sh_node_of(m, false), which = sm_int_or(m, "n", -1);
		if (n >= 0 && which >= 0 && which < SC_DOTS) {
			if (!c->measuring) {
				sc_dots_begin(c);
			}
			sc_dot(c, which, n, sm_num_or(m, "x", 0), sm_num_or(m, "y", 0));
		} else if (n >= 0) {
			sh_error("eyes: the points go from 0 to %d", SC_DOTS - 1);
		}
	} else if (!strcmp(what, "fit")) {
		double p[6] = {0}, worst = 0;
		int which = -1;
		bool fits = c->measuring && sc_dots_fit(c, p, &worst, &which);
		if (fits || which < 0) { // else this one is measured again, and the others still count
			sc_dots_end(c);
		}
		struct sm_out *o = sh_msg("eyes");
		sm_int(o, "fit", fits);
		sm_num(o, "worst", worst);
		if (fits) {
			char text[160];
			snprintf(text, sizeof(text), "%.6g,%.6g,%.6g,%.6g,%.6g,%.6g", p[0], p[1], p[2], p[3], p[4], p[5]);
			sm_str(o, "p", text);
		} else if (which >= 0) {
			sm_int(o, "n", which);
		}
		sh_send();
	} else if (!strcmp(what, "stop")) {
		sc_dots_end(c);
	} else {
		sh_error("eyes: %.40s is not one of look, fit, stop", what);
	}
}

// Once for every connection: there are eyes in this session.
static void
sh_tell_seen(void)
{
	if (sh.greeted && sh.core.gaze_had && !sh.eyes_told) {
		sh.eyes_told = true;
		sm_int(sh_msg("eyes"), "seen", 1);
		sh_send();
	}
}

static void
sh_on_immersion(const struct sm_msg *m)
{
	double v;
	if (sm_get_num(m, "value", &v)) {
		// psl-shell knows this value, and by the time it came back it would be an old one under a slider that is moved.
		// When it has come to rest it is told.
		sh_drain();
		sh.quiet = true;
		sc_set_immersion(&sh.core, v);
		sh_drain();
		sh.quiet = false;
	}
}

static void
sh_on_do(const struct sm_msg *m)
{
	const char *what = sm_get_or(m, "name", "");
	if (!strcmp(what, "home")) {
		sc_home(&sh.core, SC_BY_PROGRAM);
	} else if (!strcmp(what, "recenter")) {
		sc_recenter(&sh.core, SC_BY_PROGRAM);
	} else if (!strcmp(what, "dock")) {
		sc_dock(&sh.core);
	} else if (!strcmp(what, "room_on") || !strcmp(what, "room_off")) {
		sc_room(&sh.core, !strcmp(what, "room_on"), SC_BY_PROGRAM);
	} else {
		sh_error("do: %.40s is not one of home, recenter, dock, room_on, room_off", what);
	}
}

static void
sh_on_hello(const struct sm_msg *m)
{
	if (sm_int_or(m, "version", 0) != SM_VERSION) {
		sh_error("hello: this is version %d of the protocol", SM_VERSION);
		sh.broken = true;
		return;
	}
	sh.greeted = true;
	sh.eyes_told = false;
	const struct sh_watch *w = &sh.watch;
	struct sm_out *o = sh_msg("hello");
	sm_int(o, "version", SM_VERSION);
	sm_int(o, "scale", sh.scale);
	sm_int(o, "mr", g.blend_mode == XR_ENVIRONMENT_BLEND_MODE_ALPHA_BLEND);
	sm_str(o, "surroundings", sh_around.can);
	sm_str(o, "mode", w->said ? sc_mode_name(w->mode) : "none");
	sm_int(o, "space", sh.named ? sh.core.space : 0);
	sm_int(o, "room", sh.core.room);
	sm_str(o, "worn", w->worn < 0 ? "none" : w->worn ? "1" : "0");
	if (w->worn == 0) {
		sm_int(o, "away", (sh_boot() - w->off_ns) / (1000 * SH_MS));
	}
	sh_send();
	for (int n = 0; n < SC_MAX_NODES; n++) {
		sh.nodes[n].win.told.sent = false;
	}
	sh_tell_windows();
	if (sh.core.far) { // it has not been told (6.7)
		o = sh_msg("safety");
		sm_int(o, "on", 1);
		sh_send();
	}
	if (sh_around.late) {
		sh_tell_late();
	}
	if (sh.core.gaze_gone) {
		sm_int(sh_msg("eyes"), "lost", 1);
		sh_send();
	}
	sh_tell_seen();
	logmsg("shell: psl-shell is connected");
}

static void sh_on_picture(const struct sm_msg *m); // these are in "The picture of the view"
static void sh_picture_try(void);
static void sh_picture_end(bool wait);

static void
sh_message(const struct sm_msg *m)
{
	static const struct
	{
		const char *verb;
		void (*fn)(const struct sm_msg *m);
	} verbs[] = {
	    {"panel", sh_on_panel},   {"regions", sh_on_regions}, {"commit", sh_on_commit},       {"attach", sh_on_attach},
	    {"show", sh_on_show},     {"hide", sh_on_hide},       {"drop", sh_on_drop},           {"expect", sh_on_expect},
	    {"win", sh_on_win},       {"set", sh_on_set},         {"immersion", sh_on_immersion}, {"do", sh_on_do},
	    {"picture", sh_on_picture}, {"space", sh_on_space},   {"mode", sh_on_mode},           {"eyes", sh_on_eyes},
	};
	if (!strcmp(m->verb, "hello")) {
		sh_on_hello(m);
		return;
	}
	if (!sh.greeted) {
		sh_error("%.40s: hello comes first", m->verb);
		return;
	}
	for (size_t i = 0; i < sizeof(verbs) / sizeof(verbs[0]); i++) {
		if (!strcmp(m->verb, verbs[i].verb)) {
			verbs[i].fn(m);
		}
	}
}

/*
 * The connection (8.1).
 */

static void
sh_disconnect(const char *why)
{
	if (sh.fd < 0) {
		return;
	}
	logmsg("shell: %s; its panels go away, the windows stay", why);
	close(sh.fd);
	sh.fd = -1;
	sh.greeted = sh.broken = false;
	free(sh.photo);
	sh.photo = NULL;
	sc_dots_end(&sh.core);
	for (int n = 0; n < SC_MAX_NODES; n++) {
		if (sh_is_panel(n)) {
			sh_panel_remove(n);
		}
	}
}

static void sh_receive(void);

static void
sh_accept(void)
{
	int fd = accept4(sh.listen_fd, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
	struct ucred peer;
	socklen_t len = sizeof(peer);
	if (fd < 0) {
		return;
	}
	if (getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &peer, &len) != 0 || peer.uid != getuid()) {
		close(fd);
		return;
	}
	int size = 32 * SM_MAX; // the default does when this is refused
	(void)setsockopt(fd, SOL_SOCKET, SO_SNDBUF, &size, sizeof(size));
	sh_receive(); // what has been said by now counts: it may be that it is to be locked
	sh_disconnect("a new connection takes the place of the old one");
	sh.fd = fd;
}

static void
sh_receive(void)
{
	int64_t end = sh_mono() + SH_MESSAGES_MS * SH_MS;
	while (sh.fd >= 0 && (!sh.broken || sh.greeted) && sh_mono() < end) { // whoever is let go is heard out
		int got = sm_recv(sh.fd, &sh.in, &sh.in_fd);
		if (got == 0) {
			break;
		}
		if (got == -1) {
			sh_disconnect("psl-shell has closed the connection");
		} else if (got == -2) {
			sh_error("not a message");
		} else {
			sh_message(&sh.in);
			sh_drain();
		}
		if (sh.in_fd >= 0) {
			close(sh.in_fd);
			sh.in_fd = -1;
		}
	}
	if (sh.broken) {
		sh_disconnect("the connection to psl-shell is closed");
	}
}

// psl-shell is let in when its questions can be answered: the runtime is there, and the windows of the last run are
// back (a window that comes up closes the panel that is open).
static bool
sh_open_for_shell(void)
{
	return g.xr_ready && sh.nrestore == 0;
}

static nfds_t
sh_poll_fds(struct pollfd *fds)
{
	nfds_t n = 0;
	if (g.shell && sh_open_for_shell()) {
		fds[n++] = (struct pollfd){.fd = sh.listen_fd, .events = POLLIN};
	}
	if (sh.fd >= 0) {
		fds[n++] = (struct pollfd){.fd = sh.fd, .events = POLLIN};
	}
	return n;
}

// Before every frame, and also while there are none.
static void
sh_pump(void)
{
	if (!g.shell) {
		return;
	}
	sh_picture_end(false);
	sh_picture_try();
	if (sh_open_for_shell()) {
		sh_accept();
		sh_receive();
	}
	sh_lock_when_due(sh_boot());
	sh_mode_save();
	sh_tell_windows();
}

/*
 * Windows.
 */

static int
sh_window_node(const struct window *w)
{
	for (int n = 0; n < SC_MAX_NODES; n++) {
		if (sh_is_window(n) && sh.nodes[n].win.w == w) {
			return n;
		}
	}
	return -1;
}

// A window and its node. NULL: no room for one more, or a panel has the name.
static struct window *
sh_window_add(const char *id, const char *output)
{
	struct window *w = window_create(id);
	int n = w ? sc_node_add(&sh.core, id, SC_WINDOW) : -1;
	if (n < 0) {
		if (w) {
			w->used = false;
		}
		return NULL;
	}
	snprintf(w->output_name, sizeof(w->output_name), "%s", output);
	w->anchor = ANCHOR_ROOM;
	w->hidden = true;
	sh.nodes[n].win.w = w;
	sh.nodes[n].win.since_ns = sh_mono();
	sh_attach_to(n);
	return w;
}

static void
sh_window_remove(struct window *w)
{
	int n = sh_window_node(w);
	if (n < 0) {
		return;
	}
	logmsg("window %s: gone", w->id);
	sh_ghost_make(n);
	sc_node_remove(&sh.core, n);
	sh_drain();
	if (sh.greeted && sh.nodes[n].win.told.sent) {
		sm_str(sh_msg("gone"), "id", w->id);
		sh_send();
	}
	if (sh.nodes[n].win.pointer) {
		zwlr_virtual_pointer_v1_destroy(sh.nodes[n].win.pointer);
	}
	sh.spot.node = -1; // the next window may get this number
	sh_node_clear(n);
	window_detach(w);
	free(w->pixels);
	memset(w, 0, sizeof(*w));
}

static bool
sh_one_colour(const struct window *w)
{
	size_t size = (size_t)w->pix_w * w->pix_h * 4;
	return size <= 4 || !memcmp(w->pixels, w->pixels + 4, size - 4);
}

// Shows a new window when it has something to show (3.1).
static void
sh_window_come_up(int n)
{
	struct sh_window *win = &sh.nodes[n].win;
	struct window *w = win->w;
	if (sh_mono() < win->since_ns + SH_EMPTY_MS * SH_MS && (!w->dirty || sh_one_colour(w))) {
		w->dirty = false; // looked at, there is nothing on it
		return;
	}
	// Where nobody sees it, in another space or while it is locked, its picture waits: it takes no swapchain from the others
	int i = sh_expected(w->id);
	bool seen = sh.core.mode == SC_MODE_OPEN && (i >= 0 ? sh.expected[i].space : sh.core.nodes[n].space) == sh.core.space;
	if (seen && !sh_upload(n, (int)w->pix_w, (int)w->pix_h)) {
		return;
	}
	w->dirty = !seen;
	sc_node_size(&sh.core, n, w->pix_w, w->pix_h);
	sc_window_place(&sh.core, n, sh_expected_from(n));
	sh_drain();
}

// Whether the last picture is worth showing: false right after the output has got another size.
static bool
sh_picture_ready(int n)
{
	struct sh_node *s = &sh.nodes[n];
	const struct window *w = s->win.w;
	if (s->chain < 0 || ((int)w->pix_w == s->pw && (int)w->pix_h == s->ph)) {
		s->win.new_w = 0;
		return true;
	}
	if (s->win.new_w != w->pix_w || s->win.new_h != w->pix_h) {
		s->win.new_w = w->pix_w;
		s->win.new_h = w->pix_h;
		s->win.new_n = w->captures;
		s->win.new_ns = sh_mono();
	}
	return w->captures > s->win.new_n || sh_mono() - s->win.new_ns > SH_RESIZE_SKIP_MS * SH_MS;
}

static bool
sh_gone_black(int n) // a moment ago
{
	struct sh_node *s = &sh.nodes[n];
	const uint8_t *px = s->win.w->pixels;
	if (px[0] || px[1] || px[2] || !sh_one_colour(s->win.w)) {
		s->win.vacant = s->win.vacant && s->win.black_ns == 0; // or there is another one now
		s->win.black_ns = 0;
		return false;
	}
	if (s->win.black_ns == 0) {
		s->win.black_ns = sh_mono();
	}
	return s->chain >= 0 && !s->dirty && sh_mono() - s->win.black_ns < (s->win.vacant ? SH_VACANT_MS : SH_BLACK_MS) * SH_MS;
}

static bool
sh_newer(int n) // there is another picture than the one that is shown
{
	const struct sh_node *s = &sh.nodes[n];
	const struct window *w = s->win.w;
	return w->dirty || s->dirty || (int)w->pix_w != s->pw || (int)w->pix_h != s->ph;
}

static bool
sh_held(int n) // and it is not fit to be seen: it is cut, or black
{
	return sh_newer(n) && (!sh_picture_ready(n) || sh_gone_black(n));
}

// The window has the size of its output, except while the output has not followed the hand of the user yet.
static void
sh_window_size(int n)
{
	struct sh_node *s = &sh.nodes[n];
	struct sc_node *node = &sh.core.nodes[n];
	if (s->pw == s->win.want_w && s->ph == s->win.want_h) {
		s->win.want_ns = 0;
	}
	if ((node->w_dp != s->pw || node->h_dp != s->ph) && sh_mono() >= s->win.want_ns) {
		sc_node_size(&sh.core, n, s->pw, s->ph);
	}
}

// For list and the frame log, which both ways of running have in common.
static void
sh_window_report(int n)
{
	const struct sh_node *s = &sh.nodes[n];
	const struct sc_node *node = &sh.core.nodes[n];
	struct window *w = s->win.w;
	struct sc_pose pose;
	double mpdp;
	sc_node_drawn(&sh.core, n, &pose, &mpdp);
	memcpy(w->pos, pose.p, sizeof(w->pos));
	memcpy(w->ori, pose.q, sizeof(w->ori));
	w->width_m = node->w_dp * mpdp;
	w->want_w = (int)lround(node->w_dp);
	w->want_h = (int)lround(node->h_dp);
	w->pinned = node->locked;
	w->hidden = !node->visible;
	w->sc_w = (uint32_t)s->pw;
	w->sc_h = (uint32_t)s->ph;
	w->uploads = s->uploads;
}

static void
sh_window_update(int n)
{
	struct sh_node *s = &sh.nodes[n];
	struct window *w = s->win.w;
	const struct sc_node *node = &sh.core.nodes[n];
	if (!s->win.pointer) {
		sh_pointer_make(n);
	}
	if (!w->pixels || !w->captures || sh.nrestore > 0) {
		return;
	}
	if (!node->wanted) {
		sh_window_come_up(n);
	} else if (node->visible) {
		if (sh_newer(n) && !sh_held(n) && sh_upload(n, (int)w->pix_w, (int)w->pix_h)) {
			w->dirty = false;
		}
		sh_window_size(n);
	}
	if (node->wanted) {
		sh_window_report(n);
	}
}

/*
 * Input: from what space.h has read to what the rules engine wants (4, 5).
 */

static void
sh_vec(const XrVector3f *v, double out[3])
{
	out[0] = v->x;
	out[1] = v->y;
	out[2] = v->z;
}

static double
sh_apart(const XrHandJointLocationEXT *a, const XrHandJointLocationEXT *b)
{
	const XrVector3f *p = &a->pose.position, *q = &b->pose.position;
	return hypot(hypot((double)p->x - q->x, (double)p->y - q->y), (double)p->z - q->z);
}

// 5.4: how straight the four fingers are, 0 ... 1. Each is measured from the knuckle to the tip.
static double
sh_straight(const XrHandJointLocationEXT *joints)
{
	double sum = 0;
	for (int f = 0; f < 4; f++) {
		const XrHandJointLocationEXT *j = &joints[XR_HAND_JOINT_INDEX_PROXIMAL_EXT + 5 * f];
		double way = sh_apart(&j[0], &j[1]) + sh_apart(&j[1], &j[2]) + sh_apart(&j[2], &j[3]);
		sum += way > 0 ? sh_apart(&j[0], &j[3]) / way : 0;
	}
	return fmin(fmax((sum / 4 - 0.55) / 0.40, 0), 1);
}

static void
sh_hand_in(int h, struct sc_hand_in *out)
{
	const struct sp_effector *ef = &sp.eff[SP_HAND_LEFT + h];
	const XrHandJointLocationEXT *palm = &sp.joints[h][XR_HAND_JOINT_PALM_EXT];
	const XrHandJointLocationEXT *tip = &sp.joints[h][XR_HAND_JOINT_INDEX_TIP_EXT];
	const double down[3] = {0, -1, 0}, forth[3] = {0, 0, -1}; // out of the palm, along the fingers
	out->tracked = ef->tracked;
	if (!ef->tracked) {
		return;
	}
	out->pinch_m = ef->grip;
	memcpy(out->pinch_p, ef->pose.p, sizeof(out->pinch_p));
	out->tip_valid = (tip->locationFlags & XR_SPACE_LOCATION_POSITION_VALID_BIT) != 0;
	if (out->tip_valid) {
		out->tip[0] = tip->pose.position.x;
		out->tip[1] = tip->pose.position.y;
		out->tip[2] = tip->pose.position.z;
	}
	out->palm_valid = sp_located(palm->locationFlags);
	if (out->palm_valid) {
		struct sp_pose pose;
		sp_from_xr(&palm->pose, &pose);
		memcpy(out->palm_p, pose.p, sizeof(out->palm_p));
		quat_rotate(pose.q, down, out->palm_n);
		quat_rotate(pose.q, forth, out->palm_f);
		out->open = sh_straight(sp.joints[h]);
	}
}

static void
sh_ctrl_in(int h, struct sc_ctrl_in *out)
{
	const struct sp_effector *ef = &sp.eff[SP_CTRL_LEFT + h];
	out->tracked = ef->tracked;
	memcpy(out->aim.p, ef->pose.p, sizeof(out->aim.p));
	memcpy(out->aim.q, ef->pose.q, sizeof(out->aim.q));
	out->trigger = ef->grip;
	out->stick_y = sp.stick_y[h];
}

// One step of the rules. In a replay only the frames of the recording count, so that a frame that is held stands still.
static void
sh_step(bool rendered)
{
	static struct sc_input in;
	bool live = sp.live && !(sp.clock_on && sp.clock_ended);
	bool first = !sh.core.have_head && g.head_valid; // the dock and the windows can come up before a recording starts
	bool still = sp.clock_on && !live; // no time passes
	static const double none[6];
	memcpy(sh.core.cfg.eyes, sh.exact ? none : sh.eyes, sizeof(sh.eyes));
	sh.motion.opaque = !g.view && !sp.have_fade;
	if (still && !first) {
		mo_step(&sh.motion, &sh.core, true); // panels may have come, gone or changed all the same
		sh_around_step(true);
		return;
	}
	memset(&in, 0, sizeof(in));
	in.t = sh_seconds();
	in.head_valid = rendered && g.head_valid;
	sh_vec(&g.head.position, in.head.p);
	in.head.q[0] = g.head.orientation.x;
	in.head.q[1] = g.head.orientation.y;
	in.head.q[2] = g.head.orientation.z;
	in.head.q[3] = g.head.orientation.w;
	if (live) {
		in.gaze_valid = sp.gaze_valid;
		memcpy(in.gaze_o, sp.gaze_origin, sizeof(in.gaze_o));
		memcpy(in.gaze_d, sp.gaze_dir, sizeof(in.gaze_d));
		for (int h = 0; h < 2; h++) {
			sh_hand_in(h, &in.hand[h]);
			sh_ctrl_in(h, &in.ctrl[h]);
		}
	}
	sc_step(&sh.core, &in);
	sh_drain();
	sh_tell_seen();
	mo_switch(&sh.motion, sh_moves());
	mo_step(&sh.motion, &sh.core, still);
	sh_around_step(still);
	for (int k = 0; k < MO_GHOSTS; k++) {
		if (!mo_ghost(&sh.motion, k)) {
			sh_ghost_end(k);
		}
	}
}

/*
 * One frame.
 */

static struct
{
	XrCompositionLayerQuad quads[MO_ITEMS + 1];
	XrCompositionLayerColorScaleBiasKHR scales[MO_ITEMS + 1];
	uint32_t count;
	const XrCompositionLayerBaseHeader *layers[2 + MO_ITEMS + 1]; // what is around the user, then the quads
	uint32_t nlayers;
	XrCompositionLayerQuad windows[MAX_WINDOWS]; // the same once more, for the frame log
	struct window *shown[MAX_WINDOWS];
	uint32_t nwindows;
} sh_frame;

// pw, ph: size of the picture; w, h: the same in metres, all without the rim. Everything is blended by the alpha of its
// picture, whose colours are multiplied with it already (8.4). a: how much of it is seen, 1: as it is
static void
sh_layer(XrSpace space, const struct sh_chain *c, int pw, int ph, const struct sc_pose *at, double w, double h, double a)
{
	const double *p = at->p, *q = at->q, norm = q[0] * q[0] + q[1] * q[1] + q[2] * q[2] + q[3] * q[3];
	if (!isfinite(p[0] + p[1] + p[2]) || !(fabs(norm - 1) < 0.01) || !(w > 0 && w < 1000) || !(h > 0 && h < 1000)) {
		return; // the runtime would refuse the whole frame
	}
	XrCompositionLayerQuad *l = &sh_frame.quads[sh_frame.count];
	*l = (XrCompositionLayerQuad){
	    .type = XR_TYPE_COMPOSITION_LAYER_QUAD,
	    .layerFlags = XR_COMPOSITION_LAYER_BLEND_TEXTURE_SOURCE_ALPHA_BIT,
	    .space = space,
	    .eyeVisibility = XR_EYE_VISIBILITY_BOTH,
	    .subImage = {.swapchain = c->handle, .imageRect = {{0, 0}, {pw + 2 * SH_RIM, ph + 2 * SH_RIM}}},
	    .pose = {.orientation = {(float)q[0], (float)q[1], (float)q[2], (float)q[3]},
	             .position = {(float)p[0], (float)p[1], (float)p[2]}},
	    .size = {(float)(w * (pw + 2 * SH_RIM) / pw), (float)(h * (ph + 2 * SH_RIM) / ph)},
	};
	if (a < 1) { // the runtime applies it to colours that are not multiplied with alpha
		XrCompositionLayerColorScaleBiasKHR *k = &sh_frame.scales[sh_frame.count];
		*k = (XrCompositionLayerColorScaleBiasKHR){.type = XR_TYPE_COMPOSITION_LAYER_COLOR_SCALE_BIAS_KHR, .colorScale = {1, 1, 1, (float)a}};
		l->next = k;
	}
	sh_frame.count++;
}

// A black layer in front of the camera picture that lets a part of it through; alpha: 0 ... 255.
static void
sh_veil(int alpha, double size)
{
	static const struct sc_pose ahead = {{0, 0, -10}, {0, 0, 0, 1}};
	struct sh_chain *c = &sh.veil;
	if (sh.veil_alpha != alpha) {
		const struct sh_rect all = {-SH_RIM, -SH_RIM, c->w + SH_RIM, c->h + SH_RIM};
		uint32_t *to = sh_staging(c->w, c->h);
		for (int k = 0; k < (all.x1 - all.x0) * (all.y1 - all.y0); k++) {
			to[k] = (uint32_t)alpha << 24;
		}
		VkBufferImageCopy region = sh_copy(all);
		uint32_t i = swapchain_acquire(c->handle);
		swapchain_write(c->handle, c->images[i], &sh.staging, &region);
		sh.veil_alpha = alpha;
	}
	sh_layer(g.view_space, c, c->w, c->h, &ahead, size, size, 1);
}

// The layers of this frame, first to last (3.10).
static void
sh_layers(void)
{
	static struct mo_draw draw[MO_ITEMS];
	const struct sc *c = &sh.core;
	const int dark = (int)lround(255 * sh_around.su.veil);
	sh_frame.count = sh_frame.nwindows = 0;
	sh_frame.nlayers = g.view ? 0 : sh_around_layers(sh_frame.layers);
	if (g.blend_mode == XR_ENVIRONMENT_BLEND_MODE_ALPHA_BLEND && dark > 0) {
		sh_veil(dark, 60); // as wide as anybody can see (6.5)
	}
	int count = mo_draw_list(&sh.motion, c, draw, MO_ITEMS);
	for (int i = 0; i < count; i++) {
		const struct mo_draw *d = &draw[i];
		const struct sh_node *s = d->node >= 0 ? &sh.nodes[d->node] : NULL;
		const struct sh_ghost *k = s ? NULL : &sh.ghosts[d->ghost];
		uint32_t before = sh_frame.count;
		int chain = s ? s->chain : k->chain;
		if (chain < 0 || (s && s->uploads == 0)) {
			continue;
		}
		sh_layer(g.stage_space, &sh.chains[chain], s ? s->pw : k->pw, s ? s->ph : k->ph, &d->pose, d->w_m, d->h_m, d->a);
		if (sh_is_window(d->node) && sh_frame.count > before) {
			sh_frame.windows[sh_frame.nwindows] = sh_frame.quads[before];
			sh_frame.windows[sh_frame.nwindows].size = (XrExtent2Df){(float)d->w_m, (float)d->h_m}; // without the rim
			sh_frame.shown[sh_frame.nwindows++] = s->win.w;
		}
	}
	if (sh_frame.nlayers + sh_frame.count == 0) {
		sh_veil(0, 0.001); // without any layer the runtime goes on showing the last frame
	}
	for (uint32_t i = 0; i < sh_frame.count; i++) {
		sh_frame.layers[sh_frame.nlayers++] = (const XrCompositionLayerBaseHeader *)&sh_frame.quads[i];
	}
}

static void
sh_pictures(void)
{
	sh_restore();
	sh.chain_made = false;
	for (int n = 0; n < SC_MAX_NODES; n++) {
		const struct sh_panel *p = &sh.nodes[n].panel;
		if (sh_is_window(n)) {
			sh_window_update(n);
		} else if (sh_is_panel(n) && sh.core.nodes[n].visible && p->on.fd >= 0) {
			sh_upload(n, p->on.pw, p->on.ph);
		}
	}
	if (!g.view) {
		sh_around_load();
		sh_around_ring();
	}
}

static void pump(int timeout_ms);

static void
sh_xr_frame(void)
{
	XrFrameState fs = {.type = XR_TYPE_FRAME_STATE};
	XR_MUST(xrWaitFrame(g.session, NULL, &fs), "xrWaitFrame");
	XR_MUST(xrBeginFrame(g.session, NULL), "xrBeginFrame");
	pump(0); // that may have taken a while: the headset was off. Nobody sees a window before we have heard that it is locked (6.8)
	sp_frame_begin(fs.shouldRender); // replay: this frame of the recording, before any pose is read
	int64_t locate_ns = sh_mono();
	sh_frame.count = sh_frame.nlayers = sh_frame.nwindows = 0;
	if (fs.shouldRender) {
		locate_head(fs.predictedDisplayTime);
		if (sp.live) {
			sp_input_read(fs.predictedDisplayTime);
		}
	}
	sh_step(fs.shouldRender);
	wl_display_flush(g.display); // what the applications are told
	if (fs.shouldRender) {
		sh_pictures();
		sh_layers();
	}
	frame_end(fs.predictedDisplayTime, sh_frame.layers, sh_frame.nlayers);
	if (g.frames == 1) {
		logmsg("frame 1 submitted, %u layers", sh_frame.nlayers);
	}
	sh_state_save();
	frame_log_write(fs.predictedDisplayTime, locate_ns, sh_frame.windows, sh_frame.shown, sh_frame.nwindows);
}

/*
 * The picture of the view (8.8): copies of all that is seen go to photo.c, which draws them while the frames go on.
 */

#include "photo.h"

// The picture of a node as sh_stage() brings it into its swapchain, with its rim. Without pixels: there is none.
static struct fl_image
sh_picture_of(int n)
{
	const struct sh_node *s = &sh.nodes[n];
	const struct window *win = sh_is_window(n) ? s->win.w : NULL;
	int w = win ? (int)win->pix_w : s->panel.on.pw, h = win ? (int)win->pix_h : s->panel.on.ph;
	struct fl_image i = {.w = w + 2 * SH_RIM, .h = h + 2 * SH_RIM};
	if (win ? win->pixels != NULL : s->panel.px != NULL) {
		i.px = calloc((size_t)i.w * (size_t)i.h, 4);
	}
	for (int y = 0; i.px && y < h; y++) {
		uint32_t *d = i.px + (size_t)(y + SH_RIM) * (size_t)i.w + SH_RIM;
		if (win) {
			sh_window_row(&s->win, y, d);
		} else {
			memcpy(d, s->panel.px + (size_t)y * (size_t)w, (size_t)w * 4);
		}
	}
	return i;
}

// NULL: a picture of what is seen now is on its way. Otherwise why not, and errno says more
static const char *
sh_picture_begin(const char *file)
{
	static struct mo_draw draw[MO_ITEMS];
	static struct photo now;
	const struct sc *c = &sh.core;
	const struct sc_pose head = c->have_head ? c->head : (struct sc_pose){{0, 1.6, 0}, {0, 0, 0, 1}};
	if (photo_busy()) {
		errno = EBUSY;
		return "busy";
	}
	memcpy(now.p, head.p, sizeof(now.p));
	memcpy(now.q, head.q, sizeof(now.q));
	now.n = 0;
	now.around = sh_surroundings();
	// Behind it all is the room of the flat view in place of that of the camera, as dark as this one is (6.5), or nothing.
	now.dark = g.blend_mode == XR_ENVIRONMENT_BLEND_MODE_ALPHA_BLEND ? sh_around.su.veil : 1;
	int count = mo_draw_list(&sh.motion, c, draw, MO_ITEMS);
	for (int i = 0; i < count; i++) {
		const struct mo_draw *d = &draw[i];
		enum sc_kind kind = d->node >= 0 ? c->nodes[d->node].kind : SC_KINDS;
		if (kind == SC_KINDS || kind == SC_CURSOR || kind == SC_CORNER || kind == SC_PALM || kind == SC_TOAST ||
		    sh.nodes[d->node].uploads == 0) {
			continue;
		}
		struct fl_image img = sh_picture_of(d->node);
		if (!img.px) {
			continue;
		}
		struct fl_quad *q = &now.quads[now.n];
		*q = (struct fl_quad){.tw = img.w, .th = img.h, .fade = 1 - d->a};
		q->w = d->w_m * img.w / (img.w - 2 * SH_RIM);
		q->h = d->h_m * img.h / (img.h - 2 * SH_RIM);
		memcpy(q->p, d->pose.p, sizeof(q->p));
		memcpy(q->q, d->pose.q, sizeof(q->q));
		now.images[now.n++] = img;
	}
	return photo_start(file, &now) ? NULL : "memory";
}

static void
sh_picture_tell(const char *file, const char *why)
{
	if (why) {
		logmsg("shell: no picture of the view (%s): %s", why, strerror(errno));
	}
	if (!sh.greeted) {
		return; // whoever has asked is gone
	}
	struct sm_out *o = sh_msg("picture");
	sm_str(o, "file", file);
	sm_int(o, "ok", !why);
	sm_int(o, "w", why ? 0 : PHOTO_W);
	sm_int(o, "h", why ? 0 : PHOTO_H);
	if (why) {
		sm_str(o, "why", why);
	}
	sh_send();
}

// Tells of one that is finished; wait: finishes it before
static void
sh_picture_end(bool wait)
{
	const char *file, *why;
	if (photo_done(wait, &file, &why)) {
		sh_picture_tell(file, why);
	}
}

// Begins with the picture that psl-shell has asked for. Not while a window still shows its last picture, because the new one is
// black or cut: that is over soon.
static void
sh_picture_try(void)
{
	if (!sh.photo) {
		return;
	}
	bool held = false;
	for (int n = 0; n < SC_MAX_NODES; n++) {
		const struct window *w = sh_is_window(n) ? sh.nodes[n].win.w : NULL;
		held = held || (w && w->pixels && w->captures && sh.core.nodes[n].visible && sh_held(n));
	}
	if (held && sh_mono() < sh.photo_ns) {
		return;
	}
	char *file = sh.photo;
	sh.photo = NULL;
	const char *why = sh_picture_begin(file);
	if (why) {
		sh_picture_tell(file, why);
	}
	free(file);
}

static void
sh_on_picture(const struct sm_msg *m)
{
	const char *file = sm_get_or(m, "file", "");
	if (sh.photo) {
		errno = EBUSY;
		sh_picture_tell(file, "busy");
		return;
	}
	sh.photo = strdup(file);
	sh.photo_ns = sh_mono() + (SH_VACANT_MS + 500) * SH_MS;
	sh_picture_try();
}

static void
sh_cmd_view(const char *path, struct reply *r)
{
	const char *file;
	sh_picture_end(true); // of psl-shell
	const char *why = sh_picture_begin(path);
	if (!why) {
		photo_done(true, &file, &why);
	}
	if (why) {
		rprintf(r, "ERR no picture (%s): %s\n", why, strerror(errno));
	} else {
		rprintf(r, "OK %dx%d\n", PHOTO_W, PHOTO_H);
	}
}

/*
 * Commands of the control socket (8.5).
 *
 *   key NAME down|up        a key: crown, function, volume_up, volume_down
 *   crown TURNS             the crown has been turned; positive: less of the room is seen
 *   home | recenter         as the key does
 *   room on|off|toggle      look at the room, with nothing in front of it
 *   nodes                   one line of JSON per window and panel: where the rules have it, which is what a pinch meets; "a": how much
 *                           of it was seen in the last frame
 *   pointers                new virtual pointers for the windows, after sway has read its configuration again
 *   worn on|off [NS]        the headset has been put on, taken off (6.9), at this time of CLOCK_BOOTTIME; psl-spacectl fills it in
 *   shell TEXT              handed on to psl-shell
 *   attach ID OUTPUT        a new window; it is shown when there is something on the output
 *   detach ID | forget ID   the window is gone
 *   dump ID FILE            for a panel: the picture the runtime gets, as a PAM file with alpha (premultiplied)
 *   dump view FILE          all that is seen (8.8), as a PPM file; the frames wait until it is written
 *
 * list and status have a few more lines. What sets poses, sizes and anchors by hand is refused.
 */

static void
sh_cmd_nodes(struct reply *r)
{
	const struct sc *c = &sh.core;
	rprintf(r, "OK\n");
	for (int n = 0; n < SC_MAX_NODES; n++) {
		const struct sc_node *node = &c->nodes[n];
		char name[8 * SC_NAME];
		struct sc_pose at;
		double mpdp;
		if (!node->used) {
			continue;
		}
		sc_node_drawn(c, n, &at, &mpdp);
		sh_json_str(name, sizeof(name), node->id);
		rprintf(r, "{\"id\":%s,\"kind\":\"%s\",\"visible\":%s,\"wanted\":%s,\"a\":%.3g", name, sc_kind_name(node->kind),
		        node->visible ? "true" : "false", node->wanted ? "true" : "false", mo_seen(&sh.motion, c, n));
		rprintf(r, ",\"p\":[%.9g,%.9g,%.9g],\"q\":[%.9g,%.9g,%.9g,%.9g]", at.p[0], at.p[1], at.p[2], at.q[0], at.q[1], at.q[2], at.q[3]);
		rprintf(r, ",\"w_m\":%.9g,\"h_m\":%.9g,\"w\":%.9g,\"h\":%.9g,\"regions\":[", node->w_dp * mpdp, node->h_dp * mpdp, node->w_dp,
		        node->h_dp);
		for (int i = 0; i < node->nregions; i++) {
			const struct sc_region *e = &node->regions[i];
			sh_json_str(name, sizeof(name), e->name);
			rprintf(r, "%s[%s,\"%s\",%.9g,%.9g,%.9g,%.9g]", i ? "," : "", name, sc_region_kind_name(e->kind), e->x, e->y, e->w, e->h);
		}
		rprintf(r, "]");
		if (node->kind == SC_WINDOW) {
			rprintf(r, ",\"min\":%s,\"locked\":%s,\"only\":%s,\"focus\":%s,\"space\":%d", node->min ? "true" : "false",
			        node->locked ? "true" : "false", c->only == n ? "true" : "false", c->focus == n ? "true" : "false",
			        sh.named ? node->space : 0);
		}
		if (node->host >= 0) {
			sh_json_str(name, sizeof(name), c->nodes[node->host].id);
			rprintf(r, ",\"host\":%s,\"seat\":%d,\"stacked\":%s", name, sc_seat(c, n), node->stacked ? "true" : "false");
		}
		rprintf(r, "}\n");
	}
}

static void
sh_cmd_attach(const char *id, const char *output, struct reply *r)
{
	struct window *w = id_ok(id) ? window_find(id) : NULL;
	if (!id_ok(id) || strlen(output) >= sizeof(w->output_name)) {
		rprintf(r, "ERR bad window id or output name\n");
		return;
	}
	if (sh_is_panel(sc_node_find(&sh.core, id))) {
		rprintf(r, "ERR %s is a panel\n", id);
		return;
	}
	if (w && !strcmp(w->output_name, output)) {
		rprintf(r, "OK attached %s to %s\n", id, output);
		return;
	}
	// An output shows one window, and a window has one output. What was there before gives way.
	for (int i = 0; i < MAX_WINDOWS; i++) {
		struct window *old = &g.windows[i];
		if (old->used && (old == w || !strcmp(old->output_name, output))) {
			logmsg("window %s: detached, %s now shows %s", old->id, output, id);
			sh_window_remove(old);
		}
	}
	w = sh_window_add(id, output);
	if (!w) {
		rprintf(r, "ERR too many windows\n");
		return;
	}
	windows_bind_outputs();
	rprintf(r, "OK attached %s to %s (new window, placed automatically)%s\n", id, output, w->out ? "" : " (output not present yet)");
	logmsg("window %s: attached to %s", id, output);
}

static void
sh_cmd_detach(const char *id, struct reply *r)
{
	struct window *w = id_ok(id) ? window_find(id) : NULL;
	if (!w) {
		rprintf(r, "ERR no window %s\n", id);
		return;
	}
	sh_window_remove(w);
	rprintf(r, "OK detached %s\n", id);
}

static void
sh_cmd_dump(int n, const char *path, struct reply *r)
{
	const struct sh_panel *p = &sh.nodes[n].panel;
	FILE *f = p->px ? fopen(path, "wb") : NULL;
	if (!f) {
		rprintf(r, p->px ? "ERR cannot write the file\n" : "ERR it has no picture\n");
		return;
	}
	fprintf(f, "P7\nWIDTH %d\nHEIGHT %d\nDEPTH 4\nMAXVAL 255\nTUPLTYPE RGB_ALPHA\nENDHDR\n", p->on.pw, p->on.ph);
	for (size_t i = 0; i < (size_t)p->on.pw * (size_t)p->on.ph; i++) {
		uint32_t v = p->px[i];
		const uint8_t rgba[4] = {(uint8_t)(v >> 16), (uint8_t)(v >> 8), (uint8_t)v, (uint8_t)(v >> 24)};
		fwrite(rgba, 1, 4, f);
	}
	bool ok = !ferror(f);
	ok = fclose(f) == 0 && ok;
	rprintf(r, ok ? "OK %dx%d\n" : "ERR cannot write %dx%d pixels\n", p->on.pw, p->on.ph);
}

// key, crown, home, recenter, room. false: not one of them, or something is wrong with it
static bool
sh_cmd_action(int argc, char *const *argv)
{
	struct sc *c = &sh.core;
	const char *cmd = argv[0], *arg = argc > 1 ? argv[1] : "";
	double turns;
	if (!strcmp(cmd, "key") && argc == 3 && sc_key_from_name(arg) >= 0 && (!strcmp(argv[2], "down") || !strcmp(argv[2], "up"))) {
		sc_key(c, (enum sc_key)sc_key_from_name(arg), argv[2][0] == 'd', sh_seconds());
	} else if (!strcmp(cmd, "crown") && argc == 2 && parse_double(arg, &turns) && fabs(turns) <= 100) {
		sc_crown_turn(c, turns, sh_seconds());
	} else if (!strcmp(cmd, "home") && argc == 1) {
		sc_home(c, SC_BY_PROGRAM);
	} else if (!strcmp(cmd, "recenter") && argc == 1) {
		sc_recenter(c, SC_BY_PROGRAM);
	} else if (!strcmp(cmd, "room") && argc == 2 && (!strcmp(arg, "on") || !strcmp(arg, "off") || !strcmp(arg, "toggle"))) {
		sc_room(c, !strcmp(arg, "on") || (!strcmp(arg, "toggle") && !c->room), SC_BY_PROGRAM);
	} else {
		return false;
	}
	sh_drain();
	return true;
}

static void
sh_cmd_worn(int argc, char *const *argv, struct reply *r)
{
	bool on = argc > 1 && !strcmp(argv[1], "on");
	char *end = NULL;
	long long at = argc == 3 ? strtoll(argv[2], &end, 10) : (long long)sh_boot();
	if (argc < 2 || argc > 3 || (!on && strcmp(argv[1], "off")) || (end && (*end || at < 0))) {
		rprintf(r, "ERR worn on|off [NS]\n");
		return;
	}
	sh_worn(on, at);
	rprintf(r, "OK\n");
}

static bool
sh_word_in(const char *word, const char *list) // list: words with a blank in front of and after each
{
	char key[32];
	return snprintf(key, sizeof(key), " %s ", word) < (int)sizeof(key) && strstr(list, key);
}

// false: the command is left to the other parts of this program. line is not changed.
static bool
sh_command(const char *line, struct reply *r)
{
	char copy[4096], *argv[4] = {NULL}, *rest = NULL; // as long as a line can be
	int argc = 0;
	snprintf(copy, sizeof(copy), "%s", line);
	for (char *tok = strtok_r(copy, " \t\r\n", &rest); tok; tok = strtok_r(NULL, " \t\r\n", &rest)) {
		if (argc == 4) {
			break;
		}
		argv[argc++] = tok;
	}
	const char *cmd = argc > 0 ? argv[0] : "";
	if (sh_word_in(cmd, " key crown home recenter room ")) {
		if (!g.xr_ready) { // there is no time yet either
			rprintf(r, "ERR the runtime is not ready\n");
		} else {
			rprintf(r, sh_cmd_action(argc, argv) ? "OK\n" : "ERR wrong arguments\n");
		}
	} else if (!strcmp(cmd, "nodes") && argc == 1) {
		sh_cmd_nodes(r);
	} else if (!strcmp(cmd, "worn")) { // also before there is a runtime
		sh_cmd_worn(argc, argv, r);
	} else if (!strcmp(cmd, "pointers") && argc == 1) {
		for (int n = 0; n < SC_MAX_NODES; n++) {
			if (sh_is_window(n)) {
				sh_pointer_make(n);
			}
		}
		sh.spot.node = -1;
		rprintf(r, "OK\n");
	} else if (!strcmp(cmd, "shell") && argc > 1) {
		snprintf(copy, sizeof(copy), "%s", strstr(line, "shell") + strlen("shell "));
		copy[strcspn(copy, "\r\n")] = 0;
		sm_str(sh_msg("cmd"), "text", copy);
		sh_send();
		rprintf(r, sh.greeted && !sh.broken ? "OK\n" : "ERR psl-shell is not connected\n");
	} else if (!strcmp(cmd, "attach") && argc == 3) {
		sh_cmd_attach(argv[1], argv[2], r);
	} else if ((!strcmp(cmd, "detach") || !strcmp(cmd, "forget")) && argc == 2) {
		sh_cmd_detach(argv[1], r);
	} else if (!strcmp(cmd, "dump") && argc == 3 && !strcmp(argv[1], "view")) {
		sh_cmd_view(argv[2], r);
	} else if (!strcmp(cmd, "dump") && argc == 3 && sh_is_panel(sc_node_find(&sh.core, argv[1]))) {
		sh_cmd_dump(sc_node_find(&sh.core, argv[1]), argv[2], r);
	} else if (sh_word_in(cmd, " move moveby slide orient turnby face width scale anchor pin setpixels save summon snap vkbd ")) {
		rprintf(r, "ERR %s: with the shell the user places the windows\n", cmd);
	} else {
		return false;
	}
	return true;
}

// More lines for "status" and "list".
static void
sh_status(struct reply *r)
{
	int nodes = 0, used = 0;
	for (int n = 0; n < SC_MAX_NODES; n++) {
		nodes += sh.core.nodes[n].used;
	}
	for (int i = 0; i < sh.nchains; i++) {
		used += sh.chains[i].owner >= 0;
	}
	const struct sh_watch *w = &sh.watch;
	rprintf(r, "shell connected=%d scale=%d nodes=%d swapchains=%d/%d room=%d immersion=%.3f layers=%u mode=%s space=%d worn=%s measuring=%d\n",
	        sh.greeted, sh.scale, nodes, used, sh.nchains, sh.core.room, sh.core.immersion, sh_frame.nlayers,
	        w->said ? sc_mode_name(w->mode) : "none", sh.named ? sh.core.space : 0, w->worn < 0 ? "none" : w->worn ? "1" : "0",
	        sh.core.measuring);
	const struct su_view v = sh_surroundings();
	rprintf(r, "surroundings can=%s scenery=%s ready=%d half=%.1f seen=%.3f front=%.1f safety=%.3f\n", sh_around.can,
	        sh_around.scenery < 0 ? "none" : env_info(sh_around.scenery)->id, su_ready(&sh_around.su, sh_around.scenery),
	        v.half * 180 / SU_PI, v.a, sh.core.front, sh.core.safety);
}

static void
sh_list(struct reply *r)
{
	for (int n = 0; n < SC_MAX_NODES; n++) {
		const struct sc_node *node = &sh.core.nodes[n];
		if (sh_is_panel(n)) {
			rprintf(r, "panel id=%s kind=%s pixels=%dx%d commits=%lu uploads=%lu%s\n", node->id, sc_kind_name(node->kind),
			        sh.nodes[n].panel.on.pw, sh.nodes[n].panel.on.ph, sh.nodes[n].panel.commits, sh.nodes[n].uploads,
			        node->visible ? "" : " hidden");
		}
	}
}

/*
 * Begin and end.
 */

static void
sh_start(void)
{
	const char *path = getenv("PSL_SPACED_SHELL_SOCKET"), *scale = getenv("PSL_SPACED_SHELL_SCALE");
	struct ucred peer = {.pid = 0};
	socklen_t len = sizeof(peer);
	g.layout_source = "shell";
	snprintf(g.layout_note, sizeof(g.layout_note), "the user places the windows");
	sh.scale = scale && !strcmp(scale, "2") ? 2 : 1;
	sc_init(&sh.core);
	mo_init(&sh.motion, false);
	for (int k = 0; k < MO_GHOSTS; k++) {
		sh.ghosts[k].chain = -1;
	}
	sh_tables();
	for (int n = 0; n < SC_MAX_NODES; n++) {
		sh_node_reset(n);
	}
	default_path(sh.state_path, sizeof(sh.state_path), "XDG_RUNTIME_DIR", ".cache", "psl-desktop/shell-state");
	default_path(sh.mode_path, sizeof(sh.mode_path), "XDG_RUNTIME_DIR", ".cache", "psl-desktop/shell-mode");
	default_path(sh.path, sizeof(sh.path), "XDG_RUNTIME_DIR", ".cache", "psl-desktop/shell.sock");
	if (path && path[0]) {
		snprintf(sh.path, sizeof(sh.path), "%s", path);
	}
	mkdir_parents(sh.state_path);
	mkdir_parents(sh.path);
	sh.listen_fd = sm_listen(sh.path);
	if (sh.listen_fd < 0) {
		DIE("cannot listen on %s: %s", sh.path, strerror(errno));
	}
	if (getsockopt(wl_display_get_fd(g.display), SOL_SOCKET, SO_PEERCRED, &peer, &len) == 0) {
		sh.session = peer.pid;
	}
	sh_mode_load(); // first: nothing that is locked is seen, not even for a frame
	sh_state_load();
	if (!g.vptr_mgr || !g.seat) {
		logmsg("shell: the compositor has no virtual pointers, nothing can be clicked in a window");
	}
	if (sh.nrestore > 0 && sp_vkbd_open()) {
		// The last run may have ended in the middle of a zoom, and nobody has told the application that Ctrl is up. Only a change
		// is told, so it has to go down first.
		zwp_virtual_keyboard_v1_modifiers(sp.vkbd, SH_CTRL, 0, 0, 0);
		zwp_virtual_keyboard_v1_modifiers(sp.vkbd, 0, 0, 0, 0);
	}
	logmsg("shell: listening on %s, %d windows from the last run", sh.path, sh.nrestore);
}

static void
sh_stop(void)
{
	sh_disconnect("psl-spaced ends");
	photo_stop();
	close(sh.listen_fd);
	unlink(sh.path);
	if (!g.xr_ready) {
		return;
	}
	for (int i = 0; i < sh.nchains; i++) {
		swapchain_destroy(sh.chains[i].handle);
	}
	swapchain_destroy(sh.veil.handle);
	sh_scene_free(&sh_around.inside);
	sh_scene_free(&sh_around.next);
	if (sh_around.ring.handle != XR_NULL_HANDLE) {
		swapchain_destroy(sh_around.ring.handle);
	}
	su_free(&sh_around.su);
	staging_destroy(&sh.staging);
}
