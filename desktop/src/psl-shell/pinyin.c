// SPDX-License-Identifier: BSL-1.0
/*
 * pinyin.c - the connection to psl-pinyin, the program that makes words out of pinyin (desktop/docs/05-shell.md 9.10):
 * starts it when it is needed, asks it one thing at a time, and ends it when it is stuck. The next question starts it again.
 *
 * What the user types passes through here. Nothing of it may get into a log, not even when an answer makes no sense.
 */
#define _GNU_SOURCE
#include "typing.h"

#include <errno.h>
#include <fcntl.h>
#include <glib.h>
#include <json-c/json.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

#define PROGRAM "/usr/lib/psl-desktop/psl-pinyin"
#define DICTIONARY "/usr/share/rime-data" // of librime, which need not be installed
#define NOT_POSSIBLE 3 // the exit status without them
#define STUCK 3.0      // seconds without an answer
#define UNREADY 30.0   // seconds after the start

extern char **environ;

static struct
{
	pid_t pid;   // 0: it does not run
	int in, out; // its standard input and output
	bool ready, asked;
	char said[32768]; // the beginning of the next line
	size_t len;
	int timer;
} program;
static enum { NOT_LOOKED, THERE, NOT_THERE } there;

// Another program may stand in for it, which brings its own words.
static const char *
path(void)
{
	const char *other = getenv("PSL_SHELL_PINYIN");
	return other && other[0] ? other : PROGRAM;
}

bool
pinyin_there(void)
{
	if (there == NOT_LOOKED) {
		bool complete = access(path(), X_OK) == 0 && (strcmp(path(), PROGRAM) != 0 || access(DICTIONARY, X_OK) == 0);
		there = complete || ui_offline ? THERE : NOT_THERE;
	}
	return there == THERE;
}

bool
pinyin_ready(void)
{
	return program.ready;
}

static void
not_there(void)
{
	there = NOT_THERE;
	fprintf(stderr, "psl-shell: psl-pinyin cannot be used, there will be no Chinese to type\n");
	shell_changed(CH_SETTINGS); // the keyboard looks different now
}

/*
 * What it says
 */

static const char *
text_of(json_object *o, const char *key)
{
	json_object *v;
	const char *s = json_object_object_get_ex(o, key, &v) ? json_object_get_string(v) : NULL;
	return s && g_utf8_validate(s, -1, NULL) ? s : "";
}

static int
number_of(json_object *o, const char *key)
{
	json_object *v;
	return json_object_object_get_ex(o, key, &v) ? json_object_get_int(v) : 0;
}

static bool
flag_of(json_object *o, const char *key)
{
	json_object *v;
	return json_object_object_get_ex(o, key, &v) && json_object_get_boolean(v);
}

static void
read_answer(json_object *o, struct pinyin *p)
{
	*p = (struct pinyin){.taken = flag_of(o, "taken"), .from = MAX(number_of(o, "from"), 0), .more = flag_of(o, "more")};
	copy_str(p->commit, sizeof(p->commit), text_of(o, "commit"));
	copy_str(p->input, sizeof(p->input), text_of(o, "input"));
	copy_str(p->preedit, sizeof(p->preedit), text_of(o, "preedit"));
	p->cursor = CLAMP(number_of(o, "cursor"), 0, (int)strlen(p->preedit));
	while (((unsigned char)p->preedit[p->cursor] & 0xc0) == 0x80) {
		p->cursor--; // not in the middle of a character
	}
	json_object *words;
	bool some = json_object_object_get_ex(o, "words", &words) && json_object_is_type(words, json_type_array);
	int n = some ? (int)json_object_array_length(words) : 0;
	p->n = MIN(n, PINYIN_WORDS);
	p->more = p->more || n > p->n;
	for (int i = 0; i < p->n; i++) {
		const char *word = json_object_get_string(json_object_array_get_idx(words, (size_t)i));
		copy_str(p->word[i], sizeof(p->word[i]), word && g_utf8_validate(word, -1, NULL) ? word : "");
	}
}

/*
 * It comes and goes.
 */

// How it has ended, as waitpid() says it. It has closed its output: it is about to end, or is made to.
static int
wait_for(pid_t pid)
{
	int status = 0;
	for (int ms = 0; ms < 50; ms++) {
		if (waitpid(pid, &status, WNOHANG) != 0) {
			return status;
		}
		g_usleep(1000);
	}
	kill(pid, SIGKILL);
	waitpid(pid, &status, 0);
	return status;
}

static void
ended(void)
{
	bool ready = program.ready;
	ui_timer_stop(&program.timer);
	ui_unwatch(program.out);
	close(program.in);
	close(program.out);
	int status = wait_for(program.pid), code = WIFEXITED(status) ? WEXITSTATUS(status) : -1;
	program.pid = 0;
	program.ready = program.asked = false;
	program.len = 0;
	if (!ready && (code == NOT_POSSIBLE || code == 126 || code == 127)) { // the last two: it cannot be run
		not_there();
	} else {
		fprintf(stderr, "psl-shell: psl-pinyin has ended (%s %d)\n", code >= 0 ? "status" : "signal", code >= 0 ? code : WTERMSIG(status));
	}
	typing_answer(NULL);
}

static void
end(const char *why)
{
	fprintf(stderr, "psl-shell: psl-pinyin %s\n", why);
	kill(program.pid, SIGKILL);
	ended();
}

static void
too_late(void *data)
{
	(void)data;
	program.timer = 0;
	end(program.ready ? "does not answer" : "does not get ready");
}

static void
expect_within(double seconds)
{
	ui_timer_stop(&program.timer);
	program.timer = ui_timer(seconds, too_late, NULL);
}

// false: it makes no sense
static bool
on_line(const char *line)
{
	json_object *o = json_tokener_parse(line);
	if (!o || (program.ready ? !program.asked : !flag_of(o, "ready"))) {
		json_object_put(o);
		return false;
	}
	ui_timer_stop(&program.timer);
	if (!program.ready) {
		json_object_put(o);
		program.ready = true;
		if (program.asked) {
			expect_within(STUCK);
		}
		return true;
	}
	static struct pinyin answer;
	read_answer(o, &answer);
	json_object_put(o);
	program.asked = false;
	typing_answer(&answer); // which may ask the next thing
	return true;
}

static void
on_output(int fd, short revents, void *data)
{
	(void)revents;
	(void)data;
	ssize_t got = read(fd, program.said + program.len, sizeof(program.said) - program.len);
	if (got < 0 && (errno == EINTR || errno == EAGAIN)) {
		return;
	}
	if (got <= 0) {
		ended();
		return;
	}
	program.len += (size_t)got;
	for (char *nl; (nl = memchr(program.said, '\n', program.len));) {
		static char line[sizeof(program.said)];
		size_t n = (size_t)(nl - program.said) + 1;
		memcpy(line, program.said, n);
		line[n - 1] = 0;
		program.len -= n;
		memmove(program.said, program.said + n, program.len);
		if (!on_line(line)) {
			end("says what it should not");
			return;
		}
	}
	if (program.len == sizeof(program.said)) {
		end("says too much");
	}
}

void
pinyin_start(void)
{
	int in[2], out[2];
	if (program.pid || !pinyin_there() || pipe2(in, O_CLOEXEC) != 0) {
		return;
	}
	if (pipe2(out, O_CLOEXEC) != 0) {
		close(in[0]);
		close(in[1]);
		return;
	}
	posix_spawn_file_actions_t actions;
	posix_spawnattr_t attr;
	sigset_t none, dfl;
	sigemptyset(&none);
	sigemptyset(&dfl);
	sigaddset(&dfl, SIGPIPE); // which the shell ignores
	posix_spawn_file_actions_init(&actions);
	posix_spawn_file_actions_adddup2(&actions, in[0], 0);
	posix_spawn_file_actions_adddup2(&actions, out[1], 1);
	posix_spawnattr_init(&attr);
	posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETSIGMASK | POSIX_SPAWN_SETSIGDEF);
	posix_spawnattr_setsigmask(&attr, &none);
	posix_spawnattr_setsigdefault(&attr, &dfl);
	int rc = posix_spawn(&program.pid, path(), &actions, &attr, (char *const[]){"psl-pinyin", NULL}, environ);
	posix_spawn_file_actions_destroy(&actions);
	posix_spawnattr_destroy(&attr);
	close(in[0]);
	close(out[1]);
	if (rc != 0) {
		close(in[1]);
		close(out[0]);
		program.pid = 0;
		not_there();
		return;
	}
	program.in = in[1];
	program.out = out[0];
	fcntl(program.in, F_SETFL, O_NONBLOCK);
	fcntl(program.out, F_SETFL, O_NONBLOCK);
	ui_watch(program.out, POLLIN, on_output, NULL);
	expect_within(UNREADY);
}

static void
not_started(void *data)
{
	(void)data;
	typing_answer(NULL);
}

void
pinyin_ask(const char *line)
{
	pinyin_start();
	if (!program.pid) {
		ui_timer(0, not_started, NULL);
		return;
	}
	char text[128];
	int n = snprintf(text, sizeof(text), "%s\n", line);
	// There is always room for one line. When it does not read it any more, on_output() notices.
	ssize_t rc = write(program.in, text, (size_t)MIN(n, (int)sizeof(text) - 1));
	(void)rc;
	program.asked = true;
	if (program.ready) {
		expect_within(STUCK);
	}
}
