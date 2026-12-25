// SPDX-License-Identifier: BSL-1.0
/*
 * sway.c - the connection to sway (its IPC protocol, sway-ipc(7)): one socket for commands and
 * questions, one for events. Without sway, or while it restarts, nothing here does anything; the
 * loop tries again.
 */
#define _GNU_SOURCE
#include "sway.h"
#include "typing.h"

#include <errno.h>
#include <json-c/json.h>
#include <poll.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <unistd.h>

#define MAGIC "i3-ipc"
#define HEADER 14                  // magic, length, type (both in the byte order of the machine)
#define MAX_IN (8u << 20)          // the whole tree of a busy session is far below 1 MiB
#define MAX_OUT (256u << 10)       // more is waiting only when sway hangs
#define MAX_DEPTH 64
#define RETRY 1.5                  // s
#define TITLE_STEP 0.2             // s, some programs change their title all the time

enum // message types
{
	IPC_COMMAND = 0,
	IPC_SUBSCRIBE = 2,
	IPC_TREE = 4,
	IPC_BINDING_STATE = 12,
};
#define IPC_WORKSPACE 0x80000000u
#define IPC_MODE 0x80000002u
#define IPC_WINDOW 0x80000003u
#define IPC_BINDING 0x80000005u

struct sway_con sway_cons[MAX_CONS];
int sway_ncons;
struct sway_desk sway_desks[MAX_DESKS];
int sway_ndesks;
char sway_focus[32], sway_rest[64], sway_mode[32];
long sway_rest_corner[2];

static char outputs[MAX_DESKS][64];
static int noutputs;

struct link
{
	int fd;
	char *in, *out;
	size_t nin, nout, room; // room: size of in
};
static struct link asks = {.fd = -1}, events = {.fd = -1};
static bool tree_asked, tree_old; // an answer is on its way; it is out of date already
static bool tree_known;
static int retry_timer, title_timer;

static void try_connect(void *data);

bool
sway_on(void)
{
	return asks.fd >= 0 && tree_known;
}

bool
sway_has_output(const char *name)
{
	for (int i = 0; i < noutputs; i++) {
		if (!strcmp(outputs[i], name)) {
			return true;
		}
	}
	return false;
}

struct sway_desk *
sway_desk_find(const char *id)
{
	for (int i = 0; i < sway_ndesks; i++) {
		if (!strcmp(sway_desks[i].id, id)) {
			return &sway_desks[i];
		}
	}
	return NULL;
}

struct sway_con *
sway_con_find(long id)
{
	for (int i = 0; id && i < sway_ncons; i++) {
		if (sway_cons[i].id == id) {
			return &sway_cons[i];
		}
	}
	return NULL;
}

bool
sway_not_alone(void)
{
	const struct win *w = win_focused();
	const struct sway_desk *d = w ? sway_desk_find(w->id) : NULL;
	return d && d->cons > 1;
}

/*
 * The connection.
 */

static void
link_close(struct link *l)
{
	if (l->fd >= 0) {
		ui_unwatch(l->fd);
		close(l->fd);
	}
	free(l->in);
	free(l->out);
	*l = (struct link){.fd = -1};
}

static void
lost(const char *why)
{
	fprintf(stderr, "psl-shell: no connection to sway: %s\n", why);
	link_close(&asks);
	link_close(&events);
	tree_known = tree_asked = tree_old = false;
	sway_ncons = sway_ndesks = noutputs = 0;
	sway_focus[0] = sway_rest[0] = sway_mode[0] = 0;
	ui_timer_stop(&title_timer);
	ui_timer_stop(&retry_timer);
	retry_timer = ui_timer(RETRY, try_connect, NULL);
}

static void on_link(int fd, short revents, void *data);

// Sends what is waiting. false: the connection is broken.
static bool
flush(struct link *l)
{
	size_t done = 0;
	while (done < l->nout) {
		ssize_t n = send(l->fd, l->out + done, l->nout - done, MSG_NOSIGNAL | MSG_DONTWAIT);
		if (n < 0 && errno == EINTR) {
			continue;
		}
		if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
			break;
		}
		if (n <= 0) {
			return false;
		}
		done += (size_t)n;
	}
	memmove(l->out, l->out + done, l->nout - done);
	l->nout -= done;
	ui_watch(l->fd, l->nout ? POLLIN | POLLOUT : POLLIN, on_link, l);
	return true;
}

static void
ask(struct link *l, uint32_t type, const char *text)
{
	uint32_t len = (uint32_t)strlen(text);
	if (l->fd < 0) {
		return;
	}
	char *out = l->nout + HEADER + len > MAX_OUT ? NULL : realloc(l->out, l->nout + HEADER + len);
	if (!out) {
		fprintf(stderr, "psl-shell: sway does not read\n");
		return;
	}
	l->out = out;
	out += l->nout;
	memcpy(out, MAGIC, 6);
	memcpy(out + 6, &len, 4);
	memcpy(out + 10, &type, 4);
	memcpy(out + HEADER, text, len);
	l->nout += HEADER + len;
	// A broken connection is noticed when it is read; nothing is closed below a caller here.
	(void)flush(l);
}

void
sway_command(const char *fmt, ...)
{
	char text[1024];
	va_list ap;
	va_start(ap, fmt);
	int n = vsnprintf(text, sizeof(text), fmt, ap);
	va_end(ap);
	if (n < 0 || n >= (int)sizeof(text)) {
		fprintf(stderr, "psl-shell: a command for sway is too long: %.40s\n", text);
		return;
	}
	ask(&asks, IPC_COMMAND, text);
	tree_old = tree_asked; // sway answers in order: what is on its way is from before this command
}

void
sway_refresh(void)
{
	if (tree_asked) {
		tree_old = true;
		return;
	}
	tree_asked = asks.fd >= 0;
	ask(&asks, IPC_TREE, "");
}

/*
 * Reading the tree: root, outputs, workspaces, containers.
 */

static const char *
text_of(json_object *o, const char *key)
{
	json_object *v;
	return json_object_object_get_ex(o, key, &v) && json_object_is_type(v, json_type_string) ? json_object_get_string(v) : "";
}

static long
number_of(json_object *o, const char *key)
{
	json_object *v;
	return json_object_object_get_ex(o, key, &v) && json_object_is_type(v, json_type_int) ? (long)json_object_get_int64(v) : 0;
}

static bool
true_of(json_object *o, const char *key)
{
	json_object *v;
	return json_object_object_get_ex(o, key, &v) && json_object_get_boolean(v);
}

static size_t
list_of(json_object *o, const char *key, json_object **list)
{
	*list = NULL;
	return json_object_object_get_ex(o, key, list) && json_object_is_type(*list, json_type_array) ? json_object_array_length(*list) : 0;
}

static long origin[2]; // the corner of everything: from there sway counts where the pointer is put

static void
fill_con(struct sway_con *c, json_object *o)
{
	json_object *x11, *rect;
	if (json_object_object_get_ex(o, "rect", &rect)) {
		c->w = (double)number_of(rect, "width");
		c->h = (double)number_of(rect, "height");
		c->at[0] = (double)(number_of(rect, "x") - origin[0]);
		c->at[1] = (double)(number_of(rect, "y") - origin[1]);
	}
	if (json_object_object_get_ex(o, "geometry", &rect)) {
		c->own[0] = (double)number_of(rect, "width");
		c->own[1] = (double)number_of(rect, "height");
	}
	c->full = number_of(o, "fullscreen_mode") != 0;
	const char *app_id = text_of(o, "app_id");
	if (!app_id[0] && json_object_object_get_ex(o, "window_properties", &x11)) {
		app_id = text_of(x11, "class");
	}
	copy_line(c->app_id, sizeof(c->app_id), app_id);
	copy_line(c->title, sizeof(c->title), text_of(o, "name"));
	if (!c->title[strspn(c->title, " ")]) {
		c->title[0] = 0; // nothing in it that could be read
	}
}

// The child with this number.
static json_object *
child_of(json_object *o, long id)
{
	static const char *const keys[] = {"nodes", "floating_nodes"};
	for (int k = 0; k < 2; k++) {
		json_object *list;
		size_t n = list_of(o, keys[k], &list);
		for (size_t i = 0; i < n; i++) {
			json_object *c = json_object_array_get_idx(list, i);
			if (number_of(c, "id") == id) {
				return c;
			}
		}
	}
	return NULL;
}

// The window in it that had the keyboard last: "focus" lists the children, the last used one first.
static long
last_focus(json_object *o)
{
	long id = 0;
	for (int depth = 0; o && depth < MAX_DEPTH; depth++) {
		json_object *list;
		if (list_of(o, "focus", &list) == 0) {
			break;
		}
		id = (long)json_object_get_int64(json_object_array_get_idx(list, 0));
		o = child_of(o, id);
	}
	return id;
}

static bool shared; // the screen that is being read has more than one workspace

static void
corner_of(json_object *o, long corner[2])
{
	json_object *rect;
	if (json_object_object_get_ex(o, "rect", &rect)) {
		corner[0] = number_of(rect, "x") - origin[0];
		corner[1] = number_of(rect, "y") - origin[1];
	}
}

static void
size_of(json_object *o, long size[2])
{
	json_object *rect;
	if (json_object_object_get_ex(o, "rect", &rect)) {
		size[0] = number_of(rect, "width");
		size[1] = number_of(rect, "height");
	}
}

static void
walk(json_object *o, struct sway_desk *desk, bool floating, int depth)
{
	if (!json_object_is_type(o, json_type_object) || depth > MAX_DEPTH) {
		return;
	}
	json_object *nodes, *floats;
	size_t n = list_of(o, "nodes", &nodes), nf = list_of(o, "floating_nodes", &floats);
	const char *type = text_of(o, "type"), *name = text_of(o, "name");
	if (!strcmp(name, "__i3_scratch")) {
		return; // put aside by the user
	}
	shared = strcmp(type, "output") ? shared : n > 1;
	if (!strcmp(type, "output") && noutputs < MAX_DESKS) {
		copy_str(outputs[noutputs++], sizeof(outputs[0]), name);
		// Only one that is in view: another one would cover the picture for the headset, which is a window as well.
		const char *view = text_of(o, "current_workspace");
		if (!sway_rest[0] && strlen(view) < sizeof(sway_rest) && strncmp(view, "desk-", 5) != 0 && !strpbrk(view, "\"\\")) {
			copy_str(sway_rest, sizeof(sway_rest), view);
			corner_of(o, sway_rest_corner);
		}
	} else if (!strcmp(type, "workspace")) {
		size_t len = strncmp(name, "desk-", 5) ? 0 : strlen(name + 5);
		if (len > 0 && len < sizeof(desk->id) && sway_ndesks < MAX_DESKS) {
			desk = &sway_desks[sway_ndesks++];
			*desk = (struct sway_desk){.focus = last_focus(o), .lost = shared};
			copy_str(desk->id, sizeof(desk->id), name + 5);
			corner_of(o, desk->corner);
			size_of(o, desk->size);
		}
	} else if (number_of(o, "pid") > 0) {
		if (desk) {
			desk->cons++;
		}
		if (sway_ncons < MAX_CONS) {
			struct sway_con *c = &sway_cons[sway_ncons++];
			*c = (struct sway_con){.id = number_of(o, "id"), .pid = (pid_t)number_of(o, "pid"), .dialog = floating};
			copy_str(c->desk, sizeof(c->desk), desk ? desk->id : "");
			fill_con(c, o);
		}
	}
	if (desk && true_of(o, "focused")) {
		copy_str(sway_focus, sizeof(sway_focus), desk->id);
	}
	for (size_t i = 0; i < n; i++) {
		walk(json_object_array_get_idx(nodes, i), desk, floating, depth + 1);
	}
	for (size_t i = 0; i < nf; i++) {
		walk(json_object_array_get_idx(floats, i), desk, true, depth + 1);
	}
}

static bool
on_tree(json_object *o)
{
	// Rubbish must not look like "all windows are gone".
	if (!json_object_is_type(o, json_type_object) || strcmp(text_of(o, "type"), "root") != 0) {
		return false;
	}
	tree_asked = false;
	sway_ncons = sway_ndesks = noutputs = 0;
	sway_focus[0] = sway_rest[0] = 0;
	origin[0] = origin[1] = 0;
	corner_of(o, origin);
	walk(o, NULL, false, 0);
	tree_known = true;
	hold_focus();
	if (tree_old) {
		tree_old = false;
		sway_refresh(); // nothing is decided on what is out of date
	} else {
		wins_tree();
		typing_changed(0); // there may be a dialog now
	}
	return true;
}

/*
 * What sway says.
 */

static void
titles(void *data)
{
	(void)data;
	title_timer = 0;
	wins_titles();
}

static void
on_window(json_object *o)
{
	const char *change = text_of(o, "change");
	json_object *c;
	long id = json_object_object_get_ex(o, "container", &c) ? number_of(c, "id") : 0;
	struct sway_con *con = sway_con_find(id);
	if (!strcmp(change, "title") && con) {
		fill_con(con, c);
		title_timer = title_timer ? title_timer : ui_timer(TITLE_STEP, titles, NULL);
	} else if (!strcmp(change, "focus") && id) {
		// From a window to its dialog or back. A dialog that is only just coming up is in no list yet.
		struct sway_desk *d = sway_desk_find(con ? con->desk : sway_focus);
		if (d) {
			d->focus = id;
			typing_changed(0);
		}
	} else if (!strcmp(change, "new") || !strcmp(change, "close") || !strcmp(change, "move") || !strcmp(change, "floating") ||
	           !strcmp(change, "fullscreen_mode")) {
		sway_refresh();
	}
}

static void
on_workspace(json_object *o)
{
	const char *change = text_of(o, "change");
	json_object *now;
	if (!strcmp(change, "focus") && json_object_object_get_ex(o, "current", &now)) {
		const char *name = text_of(now, "name");
		copy_str(sway_focus, sizeof(sway_focus), strncmp(name, "desk-", 5) ? "" : name + 5);
		tree_old = tree_asked; // the one that is on its way may be from before
		hold_focus();
		floats_focus();
		return;
	}
	if (!strcmp(change, "reload")) {
		hold_again();
		floats_again(false);
	}
	sway_refresh();
}

static void
on_mode(const char *name)
{
	copy_str(sway_mode, sizeof(sway_mode), name);
	hold_binding();
}

static void
on_result(json_object *o)
{
	size_t n = json_object_is_type(o, json_type_array) ? json_object_array_length(o) : 0;
	for (size_t i = 0; i < n; i++) {
		json_object *r = json_object_array_get_idx(o, i);
		const char *error = text_of(r, "error");
		// The first: the window is gone in the meantime. The other one: Esc was not bound (hold.c).
		if (!true_of(r, "success") && strcmp(error, "No matching node.") != 0 && strncmp(error, "Could not find binding", 22) != 0) {
			fprintf(stderr, "psl-shell: sway: %s\n", error);
		}
	}
}

static bool
on_ipc(uint32_t type, const char *text, size_t len)
{
	bool ok = true;
	json_object *o = NULL;
	json_tokener *tok = json_tokener_new_ex(4 * MAX_DEPTH);
	if (tok) {
		o = json_tokener_parse_ex(tok, text, (int)len);
		json_tokener_free(tok);
	}
	if (type == IPC_TREE) {
		ok = on_tree(o);
	} else if (type == IPC_SUBSCRIBE) {
		hold_again();
		floats_again(true);
		ask(&asks, IPC_BINDING_STATE, "");
		sway_refresh(); // from now on every change is told: nothing is missed in between
	} else if (type == IPC_BINDING_STATE && o) {
		on_mode(text_of(o, "name"));
	} else if (type == IPC_COMMAND) {
		on_result(o);
	} else if (type == IPC_WINDOW && o) {
		on_window(o);
	} else if (type == IPC_WORKSPACE && o) {
		on_workspace(o);
	} else if (type == IPC_MODE && o) {
		on_mode(text_of(o, "change"));
	} else if (type == IPC_BINDING) {
		real_bound();
	}
	json_object_put(o);
	return ok;
}

static void
on_link(int fd, short revents, void *data)
{
	struct link *l = data;
	if ((revents & POLLOUT) && !flush(l)) {
		lost("it has closed it");
		return;
	}
	if (l->room - l->nin < 65536) {
		char *in = realloc(l->in, l->room + 65536);
		if (!in) {
			lost("out of memory");
			return;
		}
		l->in = in;
		l->room += 65536;
	}
	ssize_t got = recv(fd, l->in + l->nin, l->room - l->nin, MSG_DONTWAIT);
	if (got < 0 && (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK)) {
		return;
	}
	if (got <= 0) {
		lost(got < 0 ? strerror(errno) : "it has closed it");
		return;
	}
	l->nin += (size_t)got;
	size_t at = 0;
	while (l->nin - at >= HEADER) {
		uint32_t len, type;
		memcpy(&len, l->in + at + 6, 4);
		memcpy(&type, l->in + at + 10, 4);
		bool ok = memcmp(l->in + at, MAGIC, 6) == 0 && len <= MAX_IN;
		if (ok && l->nin - at < HEADER + (size_t)len) {
			break;
		}
		if (!ok || !on_ipc(type, l->in + at + HEADER, len)) {
			lost("it does not speak its protocol");
			return;
		}
		at += HEADER + (size_t)len;
	}
	memmove(l->in, l->in + at, l->nin - at);
	l->nin -= at;
}

void
sway_hear(void)
{
	if (events.fd >= 0) {
		on_link(events.fd, POLLIN, &events);
	}
}

static bool
link_open(struct link *l)
{
	struct sockaddr_un a = {.sun_family = AF_UNIX};
	const char *sock = getenv("SWAYSOCK"), *rt = getenv("XDG_RUNTIME_DIR");
	int n = sock && sock[0] ? snprintf(a.sun_path, sizeof(a.sun_path), "%s", sock)
	                        : snprintf(a.sun_path, sizeof(a.sun_path), "%s/sway-ipc.sock", rt ? rt : "");
	if (n <= 0 || n >= (int)sizeof(a.sun_path)) {
		return false;
	}
	l->fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
	if (l->fd < 0 || connect(l->fd, (const struct sockaddr *)&a, sizeof(a)) != 0) {
		link_close(l);
		return false;
	}
	ui_watch(l->fd, POLLIN, on_link, l);
	return true;
}

static void
try_connect(void *data)
{
	(void)data;
	retry_timer = 0;
	if (!link_open(&asks) || !link_open(&events)) {
		link_close(&asks);
		retry_timer = ui_timer(RETRY, try_connect, NULL);
		return;
	}
	ask(&events, IPC_SUBSCRIBE, "[\"window\",\"workspace\",\"mode\",\"binding\"]");
}

bool
sway_start(void)
{
	try_connect(NULL);
	return asks.fd >= 0;
}
