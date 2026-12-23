// SPDX-License-Identifier: BSL-1.0
// work.c - what takes long is done beside the loop, in a thread of its own (shell.h).
#define _GNU_SOURCE
#include "shell.h"

#include <fcntl.h>
#include <math.h>
#include <poll.h>
#include <pthread.h>
#include <stdlib.h>
#include <unistd.h>

struct job
{
	void (*work)(void *data), (*done)(void *data);
	void *data;
	pthread_t thread;
	int fd[2]; // the thread closes its end when it is through
	struct job *next;
};
static struct job *jobs; // that have a thread

static void *
run(void *p)
{
	struct job *j = p;
	j->work(j->data);
	close(j->fd[1]);
	return NULL;
}

static void
finished(int fd, short revents, void *p)
{
	(void)revents;
	struct job j = *(struct job *)p, **at = &jobs;
	pthread_join(j.thread, NULL);
	while (*at != p) {
		at = &(*at)->next;
	}
	*at = j.next;
	free(p);
	ui_unwatch(fd);
	close(fd);
	j.done(j.data);
}

void
in_background(void (*work)(void *data), void (*done)(void *data), void *data)
{
	struct job *j = calloc(1, sizeof(*j));
	if (j && pipe2(j->fd, O_CLOEXEC) == 0) {
		j->work = work;
		j->done = done;
		j->data = data;
		if (pthread_create(&j->thread, NULL, run, j) == 0) {
			j->next = jobs;
			jobs = j;
			ui_watch(j->fd[0], POLLIN, finished, j);
			return;
		}
		close(j->fd[0]);
		close(j->fd[1]);
	}
	free(j);
	work(data); // then it has to wait
	ui_timer(0, done, data);
}

bool
background_end(double seconds)
{
	double until = ui_now() + seconds;
	for (struct job *j = jobs; j; j = j->next) {
		struct pollfd p = {.fd = j->fd[0], .events = POLLIN};
		if (poll(&p, 1, (int)(1000 * fmax(until - ui_now(), 0))) != 1) {
			return false;
		}
	}
	return true;
}
