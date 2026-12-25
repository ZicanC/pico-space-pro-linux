// SPDX-License-Identifier: BSL-1.0
/*
 * ui.c - main loop, connection and panels (ui.h). What is drawn inside the panels is in draw.c.
 */
#define _GNU_SOURCE
#include "ui_private.h"

#include "../shell-proto/shell_proto.h"

#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

extern char **environ;

bool ui_offline;
void (*ui_on_message)(const struct sm_msg *m);
void (*ui_before_draw)(void);

/*
 * Main loop.
 */

#define MAX_CHILDREN 32
#define MAX_WATCHES (MAX_CHILDREN + 32) // what every child says is read, and a dozen others are there all the time
#define MAX_TIMERS 128

static struct
{
	int fd;
	short events;
	ui_fd_fn fn;
	void *data;
} watches[MAX_WATCHES];
static int nwatches;

static struct
{
	int id; // 0: free
	double at;
	ui_timer_fn fn;
	void *data;
} timers[MAX_TIMERS];
static int last_timer;

static bool quitting;
static int quit_code;
static volatile sig_atomic_t signalled;

double
ui_now(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

void
ui_watch(int fd, short events, ui_fd_fn fn, void *data)
{
	int i;
	for (i = 0; i < nwatches && watches[i].fd != fd; i++) {
	}
	if (i == nwatches) {
		if (nwatches >= MAX_WATCHES) {
			fprintf(stderr, "psl-shell: too many files to watch\n");
			return;
		}
		nwatches++;
	}
	watches[i].fd = fd;
	watches[i].events = events;
	watches[i].fn = fn;
	watches[i].data = data;
}

void
ui_unwatch(int fd)
{
	for (int i = 0; i < nwatches; i++) {
		if (watches[i].fd == fd) {
			watches[i] = watches[--nwatches];
			return;
		}
	}
}

int
ui_timer(double seconds, ui_timer_fn fn, void *data)
{
	for (int i = 0; i < MAX_TIMERS; i++) {
		if (timers[i].id == 0) {
			last_timer = last_timer == 0x7fffffff ? 1 : last_timer + 1;
			timers[i].id = last_timer;
			timers[i].at = ui_now() + seconds;
			timers[i].fn = fn;
			timers[i].data = data;
			return last_timer;
		}
	}
	fprintf(stderr, "psl-shell: too many timers\n");
	return 0;
}

void
ui_timer_stop(int *timer)
{
	for (int i = 0; *timer && i < MAX_TIMERS; i++) {
		if (timers[i].id == *timer) {
			timers[i].id = 0;
		}
	}
	*timer = 0;
}

static void
run_timers(void)
{
	// The oldest one first. A timer that is set by a timer runs in the next turn at the earliest.
	double now = ui_now();
	int limit = last_timer;
	for (;;) {
		int best = -1;
		for (int i = 0; i < MAX_TIMERS; i++) {
			if (timers[i].id && timers[i].id <= limit && timers[i].at <= now && (best < 0 || timers[i].at < timers[best].at)) {
				best = i;
			}
		}
		if (best < 0) {
			return;
		}
		timers[best].id = 0;
		timers[best].fn(timers[best].data);
	}
}

static struct child
{
	pid_t pid; // 0: free
	int fd;    // -1: closed
	char out[4097];
	size_t len;
	ui_done_fn done;
	void *data;
} children[MAX_CHILDREN];

static void
child_wait(void *data)
{
	struct child *c = data;
	int status = 0;
	pid_t got = waitpid(c->pid, &status, WNOHANG);
	if (got == 0) {
		// It has closed its output but still runs.
		ui_timer(0.1, child_wait, c);
		return;
	}
	ui_done_fn done = c->done;
	void *d = c->data;
	char out[sizeof(c->out)];
	memcpy(out, c->out, c->len);
	out[c->len] = 0;
	c->pid = 0;
	if (done) {
		done(got < 0 ? -1 : status, out, d);
	}
}

static void
child_read(int fd, short revents, void *data)
{
	(void)revents;
	struct child *c = data;
	char buf[1024];
	ssize_t n = read(fd, buf, sizeof(buf));
	if (n < 0 && (errno == EINTR || errno == EAGAIN)) {
		return;
	}
	if (n > 0) {
		size_t room = sizeof(c->out) - 1 - c->len;
		size_t take = (size_t)n < room ? (size_t)n : room;
		memcpy(c->out + c->len, buf, take);
		c->len += take;
		return;
	}
	ui_unwatch(fd);
	close(fd);
	c->fd = -1;
	child_wait(c);
}

bool
ui_spawn(const char *const argv[], ui_done_fn done, void *data)
{
	struct child *c = NULL;
	for (int i = 0; i < MAX_CHILDREN && !c; i++) {
		c = children[i].pid == 0 ? &children[i] : NULL;
	}
	int p[2];
	if (!c || pipe2(p, O_CLOEXEC) != 0) {
		return false;
	}
	posix_spawn_file_actions_t fa;
	posix_spawnattr_t at;
	sigset_t none, dfl;
	sigemptyset(&none);
	sigemptyset(&dfl);
	sigaddset(&dfl, SIGPIPE);
	posix_spawn_file_actions_init(&fa);
	posix_spawn_file_actions_addopen(&fa, 0, "/dev/null", O_RDONLY, 0);
	posix_spawn_file_actions_adddup2(&fa, p[1], 1);
	posix_spawnattr_init(&at);
	posix_spawnattr_setflags(&at, POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_SETSIGDEF);
	posix_spawnattr_setsigmask(&at, &none);
	posix_spawnattr_setsigdefault(&at, &dfl);
	pid_t pid;
	int rc = posix_spawnp(&pid, argv[0], &fa, &at, (char *const *)argv, environ);
	posix_spawn_file_actions_destroy(&fa);
	posix_spawnattr_destroy(&at);
	close(p[1]);
	if (rc != 0) {
		fprintf(stderr, "psl-shell: cannot run %s: %s\n", argv[0], strerror(rc));
		close(p[0]);
		return false;
	}
	fcntl(p[0], F_SETFL, O_NONBLOCK);
	*c = (struct child){.pid = pid, .fd = p[0], .done = done, .data = data};
	ui_watch(p[0], POLLIN, child_read, c);
	return true;
}

static void
on_signal(int sig)
{
	(void)sig;
	signalled = 1;
}

/*
 * Connection.
 */

static char sock_path[256];
static int sock = -1;
static bool greeted; // psl-spaced has answered our hello
static int scale = 1;
static struct sm_out out_msg;

// Messages that could not be sent yet
static struct queued
{
	struct queued *next;
	int fd; // our own copy, or -1
	size_t len;
	char data[];
} *queue_head, **queue_tail = &queue_head;

static void on_socket(int fd, short revents, void *data);
static void try_connect(void *data);

bool
ui_connected(void)
{
	return greeted;
}

static void
queue_clear(void)
{
	while (queue_head) {
		struct queued *q = queue_head;
		queue_head = q->next;
		if (q->fd >= 0) {
			close(q->fd);
		}
		free(q);
	}
	queue_tail = &queue_head;
}

static void
disconnected(void)
{
	if (sock < 0) {
		return;
	}
	ui_unwatch(sock);
	close(sock);
	sock = -1;
	greeted = false;
	queue_clear();
	panels_disconnected();
	fprintf(stderr, "psl-shell: no connection to psl-spaced\n");
	ui_timer(0.5, try_connect, NULL);
}

struct sm_out *
ui_msg(const char *verb)
{
	sm_begin(&out_msg, verb);
	return &out_msg;
}

static void
send_fd(struct sm_out *m, int fd)
{
	if (sock < 0 || ui_offline) {
		return;
	}
	if (m->bad) {
		fprintf(stderr, "psl-shell: a message is too long: %.40s\n", m->buf);
		return;
	}
	if (!queue_head) {
		if (sm_send(sock, m, fd) == 0) {
			return;
		}
		if (errno != EAGAIN && errno != EWOULDBLOCK && errno != ENOBUFS) {
			// The end of the connection is noticed when it is read; nothing may be freed below a caller here.
			return;
		}
	}
	struct queued *q = malloc(sizeof(*q) + m->len);
	if (!q) {
		return;
	}
	q->next = NULL;
	q->fd = fd >= 0 ? fcntl(fd, F_DUPFD_CLOEXEC, 3) : -1;
	q->len = m->len;
	memcpy(q->data, m->buf, m->len);
	*queue_tail = q;
	queue_tail = &q->next;
	ui_watch(sock, POLLIN | POLLOUT, on_socket, NULL);
}

void
ui_send(struct sm_out *m)
{
	if (greeted) {
		send_fd(m, -1);
	}
}

void
link_send_fd(struct sm_out *m, int fd)
{
	if (greeted) {
		send_fd(m, fd);
	}
}

static void
queue_flush(void)
{
	static struct sm_out o;
	while (queue_head) {
		struct queued *q = queue_head;
		memcpy(o.buf, q->data, q->len);
		o.len = q->len;
		o.bad = false;
		if (sm_send(sock, &o, q->fd) != 0) {
			return;
		}
		queue_head = q->next;
		if (!queue_head) {
			queue_tail = &queue_head;
		}
		if (q->fd >= 0) {
			close(q->fd);
		}
		free(q);
	}
	ui_watch(sock, POLLIN, on_socket, NULL);
}

static void
on_message(const struct sm_msg *m)
{
	if (!strcmp(m->verb, "hello")) {
		greeted = true;
		int s = sm_int_or(m, "scale", 1);
		scale = s < 1 ? 1 : s > 4 ? 4 : s;
		panels_connected(scale);
	} else if (panels_message(m)) {
		return;
	}
	if (ui_on_message) {
		ui_on_message(m);
	}
}

static void
on_socket(int fd, short revents, void *data)
{
	(void)data;
	static struct sm_msg m;
	if (revents & POLLOUT) {
		queue_flush();
	}
	// A limited number per turn, so that a burst does not keep the loop from drawing.
	for (int i = 0; i < 64; i++) {
		int got;
		int rc = sm_recv(fd, &m, &got);
		if (got >= 0) {
			close(got);
		}
		if (rc == 0) {
			return;
		}
		if (rc == -1) {
			disconnected();
			return;
		}
		if (rc == 1) {
			on_message(&m);
		}
	}
}

static void
try_connect(void *data)
{
	(void)data;
	if (sock >= 0) {
		return;
	}
	int fd = sm_connect(sock_path);
	if (fd < 0) {
		ui_timer(0.5, try_connect, NULL);
		return;
	}
	ui_connect_fd(fd);
}

void
ui_connect_fd(int fd)
{
	sock = fd;
	ui_watch(sock, POLLIN, on_socket, NULL);
	struct sm_out *m = ui_msg("hello");
	sm_int(m, "version", SM_VERSION);
	send_fd(m, -1);
}

void
ui_connect(const char *path)
{
	snprintf(sock_path, sizeof(sock_path), "%s", path);
	try_connect(NULL);
}

/*
 * The loop itself.
 */

void
ui_quit(int code)
{
	quitting = true;
	quit_code = code;
}

int
ui_run(void)
{
	struct sigaction sa = {.sa_handler = on_signal};
	sigaction(SIGTERM, &sa, NULL);
	sigaction(SIGINT, &sa, NULL);
	signal(SIGPIPE, SIG_IGN);
	// The two are let through only while ppoll() waits, so that none is missed in between.
	sigset_t both, before;
	sigemptyset(&both);
	sigaddset(&both, SIGTERM);
	sigaddset(&both, SIGINT);
	sigprocmask(SIG_BLOCK, &both, &before);
	while (!quitting && !signalled) {
		if (ui_before_draw) {
			ui_before_draw();
		}
		panels_draw();
		double wait = -1, now = ui_now();
		for (int i = 0; i < MAX_TIMERS; i++) {
			if (timers[i].id) {
				double left = timers[i].at - now;
				left = left < 0 ? 0 : left;
				wait = wait < 0 || left < wait ? left : wait;
			}
		}
		struct pollfd pfd[MAX_WATCHES];
		int n = nwatches;
		for (int i = 0; i < n; i++) {
			pfd[i] = (struct pollfd){.fd = watches[i].fd, .events = watches[i].events};
		}
		wait = wait > 3600 ? 3600 : wait;
		struct timespec ts = {.tv_sec = (time_t)wait, .tv_nsec = (long)((wait - floor(wait)) * 1e9)};
		int got = ppoll(pfd, (nfds_t)n, wait < 0 ? NULL : &ts, &before);
		if (got < 0 && errno != EINTR) {
			perror("psl-shell: poll");
			return 1;
		}
		if (got < 0) {
			continue; // a signal: nothing has been filled in
		}
		// What has come is read first. Many a timer is about something that has not come in time, and after the shell has been busy
		// for a while it may be there.
		for (int i = 0; i < n && !quitting; i++) {
			if (!pfd[i].revents) {
				continue;
			}
			// A handler may have removed this watch, or replaced it.
			for (int k = 0; k < nwatches; k++) {
				if (watches[k].fd == pfd[i].fd) {
					watches[k].fn(watches[k].fd, pfd[i].revents, watches[k].data);
					break;
				}
			}
		}
		if (!quitting) {
			run_timers();
		}
	}
	return quit_code;
}
