// SPDX-License-Identifier: BSL-1.0
/*
 * wins.c - the windows of the applications (05-shell.md 8.2, 8.3 and 10.3). psl-spaced knows where a
 * window is and whether it is seen; sway has what the application has opened: its title, its
 * process, whether it is there at all. A window <id> is the workspace desk-<id>, alone on a
 * virtual output of its own.
 */
#define _GNU_SOURCE
#include "sway.h"
#include "typing.h"

#include "../shell-proto/shell_proto.h"

#include <ctype.h>
#include <math.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/wait.h>
#include <unistd.h>

#define ID_MAX 24        // characters of a new window id
#define HELLO_WAIT 0.5   // s, psl-spaced sends its windows right after its hello
#define CLOSE_WAIT 5.0   // s an application gets to close a window
#define START_TIME 5.0   // s after a window came up in which another one may take its place (a splash screen) ...
#define START_GRACE 1.5  // s ... after so long without any
#define EMPTY_GRACE 2.0  // s without a window for a place that has had one, though it was never seen here
#define OPEN_LIMIT 65.0  // s, longer than psl-desktopctl open waits for a window
#define REAP_AGAIN 5.0   // s before the same place is given back once more
#define REST_WAIT 0.3    // s without a window that has the focus; when it changes the old one is told first
// The picture for the headset is a window as well, Monado's. When another one is in front of it, it gets no frames and
// stands still.
#define PICTURE_BACK "[app_id=\"^openxr$\"] fullscreen enable"

struct win wins[MAX_WINS];
static struct more // about wins[], at the same place
{
	bool known;      // psl-spaced has it. wins[].used follows when it has come up
	bool told;       // since the last hello
	long con;        // the window of the application, 0: none
	bool to_close;   // as soon as sway has said what is there
	double up_at;
	int close_timer; // set: the application has been asked to close it
	long newest;     // sway's number for the last window that had come until then
	long dialogs;    // its number for the last dialog in there, 1: there has been none, 0: nobody has looked yet
	long seen;       // the window of the application whose process has been looked at ...
	const char *law; // ... and how that scrolls (4.5)
	const char *law_told; // what psl-spaced has heard of it since the last hello, NULL: nothing
	bool fixed_told;      // the same for the size that nobody can change
	char dialog_told[48]; // where a dialog is in it, as psl-spaced has heard it together with the law
} more[MAX_WINS];
static unsigned long uses;
static char focus_at[32]; // the window sway was told to give the keyboard to
static int hello_timer, look_timer, rest_timer;

/*
 * Which application a window id was made for. It is kept in a file, because this program may be started again while
 * the windows stay.
 */

#define MAX_PAIRS 64
static struct pair
{
	char win[32];
	char app[64]; // "": not known
	bool up;      // it has come up
	bool ours;    // made since this program was started
} pairs[MAX_PAIRS];
static int npairs;

static const char *
pairs_path(void)
{
	static char path[256];
	const char *rt = getenv("XDG_RUNTIME_DIR");
	int n = snprintf(path, sizeof(path), "%s/psl-desktop/shell-apps", rt ? rt : "");
	return rt && n < (int)sizeof(path) ? path : NULL;
}

static struct pair *
pair_find(const char *id)
{
	for (int i = 0; i < npairs; i++) {
		if (!strcmp(pairs[i].win, id)) {
			return &pairs[i];
		}
	}
	return NULL;
}

static void
pairs_save(void)
{
	static char text[MAX_PAIRS * 112];
	size_t n = 0;
	text[0] = 0;
	for (int i = 0; i < npairs; i++) {
		n += (size_t)snprintf(text + n, sizeof(text) - n, "%s %s %s\n", pairs[i].win, pairs[i].up ? "up" : "opening", pairs[i].app);
	}
	if (pairs_path() && !write_file(pairs_path(), text)) {
		perror("psl-shell: shell-apps cannot be written");
	}
}

static void
pair_add(const char *id, const char *app, bool up)
{
	if (npairs == MAX_PAIRS) {
		memmove(&pairs[0], &pairs[1], (size_t)--npairs * sizeof(pairs[0]));
	}
	struct pair *p = &pairs[npairs++];
	copy_str(p->win, sizeof(p->win), id);
	copy_str(p->app, sizeof(p->app), app);
	p->up = up;
	p->ours = false;
}

void
wins_forget_id(const char *id)
{
	struct pair *p = pair_find(id);
	app_opened(id); // nobody waits for it any more
	if (p) {
		memmove(p, p + 1, (size_t)(&pairs[--npairs] - p) * sizeof(*p));
		pairs_save();
	}
}

// Window ids and names of outputs become part of commands for sway.
static bool
word_ok(const char *s, size_t size)
{
	size_t n = strlen(s);
	for (const char *c = s; *c; c++) {
		if (!isalnum((unsigned char)*c) && *c != '-' && *c != '_') {
			return false;
		}
	}
	return n > 0 && n < size;
}

static void
pairs_load(void)
{
	char *text = pairs_path() ? read_file(pairs_path(), 65536) : NULL;
	for (char *save = NULL, *line = text ? strtok_r(text, "\n", &save) : NULL; line; line = strtok_r(NULL, "\n", &save)) {
		char *state = strchr(line, ' '), *app = state ? strchr(state + 1, ' ') : NULL;
		if (app) {
			*state++ = 0;
			*app++ = 0;
			if (word_ok(line, sizeof(wins[0].id)) && !pair_find(line)) {
				pair_add(line, app, !strcmp(state, "up"));
			}
		}
	}
	free(text);
}

/*
 * Window ids.
 */

static int
slot(const char *id)
{
	for (int i = 0; i < MAX_WINS; i++) {
		if (more[i].known && !strcmp(wins[i].id, id)) {
			return i;
		}
	}
	return -1;
}

// The name of an application with nothing but A-Za-z0-9_- in it.
static void
base_id(const char *app, char out[ID_MAX + 1])
{
	int n = 0;
	for (const char *c = app; *c && n < ID_MAX; c++) {
		if (isalnum((unsigned char)*c) || *c == '_') {
			out[n++] = *c;
		} else if (n > 0 && out[n - 1] != '-') {
			out[n++] = '-';
		}
	}
	while (n > 0 && out[n - 1] == '-') {
		n--;
	}
	out[n] = 0;
	if (n == 0) {
		copy_str(out, ID_MAX + 1, "app");
	}
}

static bool job_busy(const char *win);

// The names of the panels (9): psl-spaced has one set of names for windows and panels, and some panels are only there while
// they are needed.
static const char panel_ids[] = "library,dock,control,tasks,notes,popup,menu,dialog,power,toast,volume,immersion,"
                                "corner,cursor,palm,keyboard,keyboard-call,tip,spaces,pin,setup,eyes,lesson";

void
wins_new_id(const char *app, char out[32])
{
	char base[ID_MAX + 1], end[16] = "";
	base_id(app[0] ? app : "window", base);
	for (int n = 2;; n++) {
		int len = (int)strnlen(base, ID_MAX - strlen(end));
		while (base[len - 1] == '-') {
			len--; // it was cut there; the first one is never a -
		}
		snprintf(out, 32, "%.*s%s", len, base, end);
		if (!list_has(panel_ids, out) && slot(out) < 0 && !pair_find(out) && !sway_desk_find(out) && !job_busy(out)) {
			break;
		}
		snprintf(end, sizeof(end), "-%d", n);
	}
	pair_add(out, app, false);
	pairs[npairs - 1].ours = true;
	pairs_save();
}

// The application whose window ids look like this one.
static const struct app *
app_of_id(const char *id)
{
	char name[32], base[ID_MAX + 1];
	copy_str(name, sizeof(name), id);
	char *number = strrchr(name, '-');
	if (number && number[1] && strspn(number + 1, "0123456789") == strlen(number + 1)) {
		*number = 0;
	}
	for (int k = 0; k < napps; k++) {
		base_id(apps[k].id, base);
		if (!strcmp(base, name)) {
			return &apps[k];
		}
	}
	return NULL;
}

// The application of a window: the one it was opened for, else what its app_id says, else what its id was made of.
static void
match_app(int i)
{
	const struct pair *p = pair_find(wins[i].id);
	if (p && p->app[0]) {
		copy_str(wins[i].app, sizeof(wins[i].app), p->app);
		return;
	}
	const struct sway_con *c = sway_con_find(more[i].con);
	const struct app *a = c ? app_of_app_id(c->app_id) : NULL;
	a = a ? a : app_of_id(wins[i].id);
	copy_str(wins[i].app, sizeof(wins[i].app), a ? a->id : "");
}

/*
 * What the others ask.
 */

struct win *
win_find(const char *id)
{
	for (int i = 0; i < MAX_WINS; i++) {
		if (wins[i].used && !strcmp(wins[i].id, id)) {
			return &wins[i];
		}
	}
	return NULL;
}

struct win *
win_focused(void)
{
	for (int i = 0; i < MAX_WINS; i++) {
		if (wins[i].used && wins[i].focus) {
			return &wins[i];
		}
	}
	return NULL;
}

bool
win_here(const struct win *w)
{
	return !w->space || w->space == space_now;
}

int
win_count(void)
{
	int n = 0;
	for (int i = 0; i < MAX_WINS; i++) {
		n += wins[i].used && win_here(&wins[i]);
	}
	return n;
}

static int
of_app(const struct app *a, struct win **out, int max, bool any)
{
	unsigned long below = ~0ul;
	int n = 0;
	while (n < max) {
		struct win *best = NULL;
		for (int i = 0; i < MAX_WINS; i++) {
			if (wins[i].used && !strcmp(wins[i].app, a->id) && wins[i].order < below && (any || win_here(&wins[i])) &&
			    (!best || wins[i].order > best->order)) {
				best = &wins[i];
			}
		}
		if (!best) {
			break;
		}
		below = best->order;
		out[n++] = best;
	}
	return n;
}

int
win_of_app(const struct app *a, struct win **out, int max)
{
	return of_app(a, out, max, false);
}

int
win_of_app_any(const struct app *a, struct win **out, int max)
{
	return of_app(a, out, max, true);
}

int
win_group(const struct win *w, struct win *out[GROUP])
{
	int n = 0;
	for (int seat = -1; w->host[0] && seat <= 1; seat++) {
		for (int i = 0; i < MAX_WINS; i++) {
			if (n < GROUP && wins[i].used && wins[i].seat == seat && !strcmp(wins[i].host, w->host)) {
				out[n++] = &wins[i];
			}
		}
	}
	if (n < 2) { // the others have not been told yet, or have gone just now
		out[0] = &wins[w - wins];
		n = 1;
	} else if (n == 2 && w->stacked && !strcmp(out[0]->id, w->host)) { // of two the main window is always the lower one
		out[0] = out[1];
		out[1] = win_find(w->host);
	}
	return n;
}

bool
win_there(const struct win *w)
{
	const struct more *m = &more[w - wins];
	const struct sway_desk *d = sway_desk_find(w->id);
	// A window without a workspace desk-* is somebody else's, unless its output has gone: nothing is known about it here.
	bool other = !d && (!w->output[0] || sway_has_output(w->output));
	// Just after this program has started, sway may have told of the window while update() has not looked at that yet.
	return m->con || (d && d->cons) || !sway_on() || other || ui_now() - m->up_at < START_TIME;
}

const char *
win_name(const struct win *w)
{
	const struct app *a = app_find(w->app);
	return a ? a->name : w->title[0] ? w->title : w->id;
}

bool
wins_room(void)
{
	int n = 0;
	for (int i = 0; i < MAX_WINS; i++) {
		n += more[i].known;
	}
	for (int i = 0; i < npairs; i++) {
		n += !pairs[i].up && slot(pairs[i].win) < 0;
	}
	return n < MAX_WINS;
}

/*
 * What is done with a window.
 */

static struct sm_out *
win_msg(const struct win *w, const char *what)
{
	struct sm_out *m = ui_msg("win");
	sm_str(m, "id", w->id);
	sm_str(m, "do", what);
	return m;
}

static void
send_win(const struct win *w, const char *what, const char *from)
{
	struct sm_out *m = win_msg(w, what);
	if (from) {
		sm_str(m, "from", from);
	}
	ui_send(m);
}

void
win_raise(struct win *w, const char *from)
{
	send_win(w, "raise", from);
}

void
win_minimise(struct win *w)
{
	send_win(w, "min", NULL);
}

void
win_lock(struct win *w, bool on)
{
	send_win(w, on ? "lock" : "unlock", NULL);
}

struct win *
win_only_one(const struct win *w)
{
	struct win *group[GROUP];
	int n = win_group(w, group);
	for (int i = 0; i < n; i++) {
		if (group[i]->only) {
			return group[i];
		}
	}
	return NULL;
}

void
win_only(struct win *w)
{
	const struct win *one = win_only_one(w);
	send_win(one ? one : w, one ? "unonly" : "only", NULL);
}

static void
send_space(const struct win *w, int space, const char *from)
{
	struct sm_out *m = win_msg(w, "space");
	sm_int(m, "space", space);
	if (from) {
		sm_str(m, "from", from);
	}
	ui_send(m);
}

void
win_to_space(struct win *w, int space)
{
	send_space(w, space, NULL);
}

void
win_fetch(struct win *w, const char *from)
{
	const struct space *s = space_find(w->space);
	if (s && s->id != space_now) {
		char text[200];
		snprintf(text, sizeof(text), T("It was in %s, now it is here", "从“%s”移到了这里"), space_name(s));
		toast_icon("spaces", text);
		send_space(w, space_now, from);
	}
	win_raise(w, from);
}

void
win_visit(struct win *w, const char *from)
{
	space_go(w->space);
	win_raise(w, from);
}

static int
by_use(const void *a, const void *b)
{
	const struct win *x = *(struct win *const *)a, *y = *(struct win *const *)b;
	return x->order < y->order ? -1 : x->order > y->order;
}

// What comes into view is called to the front there (3.12). So the one that was used last goes last, of a group only that one,
// which takes the others along, and what was minimised is minimised again.
void
wins_leave_space(int space, int to)
{
	struct win *list[MAX_WINS];
	int n = 0;
	for (int i = 0; i < MAX_WINS; i++) {
		if (more[i].known && wins[i].space == space) {
			list[n++] = &wins[i];
		}
	}
	qsort(list, (size_t)n, sizeof(list[0]), by_use);
	for (int i = 0; i < n; i++) {
		bool last = true;
		for (int k = i + 1; k < n; k++) {
			last = last && (!list[i]->host[0] || strcmp(list[i]->host, list[k]->host) != 0);
		}
		if (last) {
			win_to_space(list[i], to);
		}
	}
	for (int i = 0; i < n; i++) {
		if (list[i]->min) {
			win_minimise(list[i]);
		}
	}
}

void
win_join(struct win *w, const struct win *with)
{
	struct sm_out *m = win_msg(w, "join");
	sm_str(m, "with", with->id);
	ui_send(m);
}

void
win_split(struct win *w)
{
	send_win(w, "split", NULL);
}

void
win_stack(struct win *w, bool on)
{
	send_win(w, on ? "stack" : "row", NULL);
}

/*
 * psl-desktopctl adopt and reap: programs that run for a moment.
 */

#define MAX_JOBS 24
static struct job
{
	enum
	{
		J_FREE,
		J_BUSY,
		J_FAILED, // adopt: this window stays where it is
	} state;
	char win[32];
	long con; // adopt: the window that gets a place, reap: 0
} jobs[MAX_JOBS];

static bool
job_busy(const char *win)
{
	for (int i = 0; i < MAX_JOBS; i++) {
		if (jobs[i].state == J_BUSY && !strcmp(jobs[i].win, win)) {
			return true;
		}
	}
	return false;
}

static void
job_done(int result, const char *out, void *data)
{
	(void)out;
	struct job *j = data;
	bool ok = WIFEXITED(result) && WEXITSTATUS(result) == 0;
	j->state = !ok && j->con ? J_FAILED : J_FREE;
	if (!ok) {
		fprintf(stderr, "psl-shell: psl-desktopctl %s %s has failed\n", j->con ? "adopt" : "reap", j->win);
	}
	if (j->con ? !ok : ok && slot(j->win) < 0) {
		wins_forget_id(j->win); // it has got no place; it has given it back
	}
	sway_refresh();
}

// A window that could not get a place is remembered until it is gone. urgent: but not when nothing else is free.
static struct job *
job_slot(bool urgent)
{
	struct job *failed = NULL;
	for (int i = 0; i < MAX_JOBS; i++) {
		struct job *j = &jobs[i];
		if (j->state == J_FREE || (j->state == J_FAILED && !sway_con_find(j->con))) {
			return j;
		}
		failed = j->state == J_FAILED ? j : failed;
	}
	return urgent ? failed : NULL;
}

static void
job_run(struct job *j, const char *win, long con, const char *const argv[])
{
	*j = (struct job){.state = J_BUSY, .con = con};
	copy_str(j->win, sizeof(j->win), win);
	if (!ui_spawn(argv, job_done, j)) {
		job_done(-1, "", j);
	}
}

static void
reap(const char *id)
{
	const char *argv[] = {"psl-desktopctl", "reap", id, NULL};
	struct job *j = job_busy(id) ? NULL : job_slot(true);
	if (j) {
		job_run(j, id, 0, argv);
	}
}

/*
 * Closing.
 */

// Whether the application has opened something since it was asked to close wins[i]: a question, whether to save for
// example. sway counts its windows upwards. The question may come from another program that opens dialogs for this one.
static bool
asks_itself(int i)
{
	const struct sway_con *c = sway_con_find(more[i].con);
	for (int k = 0; c && k < sway_ncons; k++) {
		const struct sway_con *o = &sway_cons[k];
		if (o->id > more[i].newest && (o->pid == c->pid || (o->dialog && !strcmp(o->desk, wins[i].id)))) {
			return true;
		}
	}
	return false;
}

struct question
{
	long con;
	pid_t pid;
	bool elsewhere; // it has a button that leads to the window
	struct question *next;
};

static struct question *asked; // those without an answer so far

static void
answered(int button, void *data)
{
	struct question *q = data;
	const struct sway_con *c = sway_con_find(q->con);
	for (struct question **at = &asked; *at; at = &(*at)->next) {
		if (*at == q) {
			*at = q->next;
			break;
		}
	}
	bool look = q->elsewhere && button == 1, end = button == (q->elsewhere ? 2 : 1);
	for (int i = 0; look && c && i < MAX_WINS; i++) {
		if (more[i].con == c->id) {
			win_visit(&wins[i], NULL);
		}
	}
	// Only the process that still has this window.
	if (end && c && c->pid == q->pid && q->pid > 1 && q->pid != getpid() && kill(q->pid, SIGKILL) != 0) {
		perror("psl-shell: kill");
		toast(T("It could not be ended", "没能结束它"));
	}
	free(q);
}

static void
still_open(void *data)
{
	struct more *m = data;
	struct win *w = &wins[m - more];
	const struct sway_con *c = sway_con_find(m->con);
	m->close_timer = 0;
	if (!c) {
		return;
	}
	bool elsewhere = !win_here(w);
	if (!w->visible && !elsewhere) {
		win_raise(w, NULL); // it may show there what it is waiting for
	}
	bool others = false;
	for (int i = 0; i < MAX_WINS; i++) {
		const struct sway_con *o = sway_con_find(more[i].con);
		others = others || (o && o != c && o->pid == c->pid);
	}
	char name[121], title[160], text[400];
	copy_str(name, sizeof(name), win_name(w));
	snprintf(title, sizeof(title), T("%s is still open", "“%s”还没有关闭"), name);
	snprintf(text, sizeof(text), "%s%s",
	         T("It may be waiting for your answer. If you end it, what is not saved is lost.",
	           "它可能在等你回答。强制结束会丢掉没有保存的内容。"),
	         others ? T(" Its other windows close as well.", "它的其他窗口也会一起关掉。") : "");
	const char *const here[] = {T("Wait", "再等等"), T("End it", "强制结束")};
	const char *const there[] = {here[0], T("Take a look", "去看看"), here[1]};
	struct question *q = malloc(sizeof(*q));
	if (q) {
		*q = (struct question){.con = c->id, .pid = c->pid, .elsewhere = elsewhere, .next = asked};
		asked = q;
		dialog_ask(title, text, elsewhere ? there : here, elsewhere ? 3 : 2, elsewhere ? 2 : 1, answered, q);
	}
}

void
win_close(struct win *w)
{
	struct more *m = &more[w - wins];
	if (!sway_on()) {
		toast(T("Without sway no window can be closed", "没有连上 sway，关不了窗口"));
		return;
	}
	if (!m->con) {
		m->to_close = true; // it has only just come up, or only its frame is left
		sway_refresh();
		return;
	}
	m->newest = 0;
	real_left(); // before the window goes (candidates.c)
	typing_flush();
	// While one of its menus is open, GTK does not listen. sway closes that when the keyboard goes elsewhere, be it for a moment.
	const struct sway_desk *d = strcmp(focus_at, w->id) ? NULL : sway_desk_find(w->id);
	if (d && d->focus && sway_rest[0]) {
		sway_command("workspace \"%s\"; [con_id=%ld] focus", sway_rest, d->focus);
		keyboard_window_closes(w->id);
	}
	for (int i = 0; i < sway_ncons; i++) {
		const struct sway_con *c = &sway_cons[i];
		if (c->id == m->con || (!c->dialog && !strcmp(c->desk, w->id))) {
			sway_command("[con_id=%ld] kill", c->id);
		}
		m->newest = c->id > m->newest ? c->id : m->newest;
	}
	ui_timer_stop(&m->close_timer);
	m->close_timer = ui_timer(CLOSE_WAIT, still_open, m);
}

#define ASK_FROM 3 // closing so many windows at once is asked for (9.7)

struct several
{
	int n;
	char id[MAX_WINS][32]; // by the time of the answer another space may be in view, and other windows may have come
};
static bool several_asked; // the question is there: the second of two quick pinches does not make it two

static void
close_several(int button, void *data)
{
	struct several *s = data;
	for (int i = 0; button == 1 && i < s->n; i++) {
		struct win *w = win_find(s->id[i]);
		if (w) {
			win_close(w);
		}
	}
	free(s);
}

static void
several_answered(int button, void *data)
{
	several_asked = false;
	close_several(button, data);
}

void
wins_close(struct win *const list[], int n)
{
	struct several *s = calloc(1, sizeof(*s));
	for (int i = 0; s && i < n; i++) {
		copy_str(s->id[s->n++], sizeof(s->id[0]), list[i]->id);
	}
	if (!s || n < ASK_FROM || several_asked) {
		close_several(s && n < ASK_FROM, s);
		return;
	}
	several_asked = true;
	char title[96];
	snprintf(title, sizeof(title), T("Close all %d windows?", "关闭全部 %d 个窗口？"), n);
	const char *const buttons[] = {T("Cancel", "取消"), T("Close all", "全部关闭")};
	dialog_ask(title, T("What has not been saved can be lost.", "没有保存的内容可能会丢失。"), buttons, 2, 1, several_answered, s);
}

/*
 * What sway has, put together with what psl-spaced has.
 */

static struct win before[MAX_WINS];

static void
note_state(void)
{
	memcpy(before, wins, sizeof(wins));
}

static void
tell_changes(void)
{
	if (memcmp(before, wins, sizeof(wins)) != 0) {
		shell_changed(CH_WINS);
	}
}

// The window of the application in the workspace of wins[i]: the one that was there first, a dialog only when there is
// nothing else. When another program's window has got in, the app_id tells which is the right one.
static const struct sway_con *
main_con(int i)
{
	const struct sway_con *best = NULL;
	int best_score = 0;
	char own[40];
	snprintf(own, sizeof(own), "psl-%s", wins[i].id);
	const struct app *a = app_find(wins[i].app);
	for (int k = 0; k < sway_ncons; k++) {
		const struct sway_con *c = &sway_cons[k];
		if (strcmp(c->desk, wins[i].id) != 0) {
			continue;
		}
		bool mine = !strcmp(c->app_id, own) || (a && a == app_of_app_id(c->app_id));
		int score = 1 + (c->dialog ? 0 : 4) + (c->id == more[i].con ? 2 : 0) + (mine && !more[i].con ? 1 : 0);
		if (score > best_score || (score == best_score && c->id < best->id)) {
			best = c;
			best_score = score;
		}
	}
	return best;
}

// Only its own program moves a window away from its place: full screen on a screen that it names itself. Most name the
// first one, which is the headset's.
static void
bring_back(int i)
{
	struct sway_con *c = sway_con_find(more[i].con);
	struct sway_desk *home = sway_desk_find(wins[i].id);
	if (!c || !home || !strcmp(c->desk, wins[i].id)) {
		return;
	}
	struct sway_desk *there = sway_desk_find(c->desk);
	sway_command("[con_id=%ld] move container to workspace desk-%s; " PICTURE_BACK, c->id, wins[i].id);
	copy_str(c->desk, sizeof(c->desk), wins[i].id);
	home->cons++;
	if (there) {
		there->cons--;
	}
}

// How a program scrolls (4.5): by what is loaded into it.
static const char *
law_of(pid_t pid)
{
	const char *law = "none";
	char path[64], *line = NULL;
	size_t room = 0;
	snprintf(path, sizeof(path), "/proc/%ld/maps", (long)pid);
	FILE *f = fopen(path, "re");
	while (f && getline(&line, &room, f) > 0) {
		const char *file = strrchr(line, '/');
		if (file && !strncmp(file, "/netsurf-gtk3", 13)) {
			law = "netsurf"; // it has GTK as well, but scrolls by itself
			break;
		}
		law = file && !strncmp(file, "/libgtk-3.so", 12) ? "gtk3" : law;
	}
	free(line);
	if (f) {
		fclose(f);
	}
	return law;
}

// Where the dialog is that wins[i] has opened last, or "": that scrolls by its own size (4.5).
static void
dialog_in(int i, char out[48])
{
	const struct sway_con *last = NULL;
	const struct sway_desk *d = sway_desk_find(wins[i].id);
	for (int k = 0; k < sway_ncons; k++) {
		const struct sway_con *c = &sway_cons[k];
		if (c->dialog && c->id != more[i].con && !strcmp(c->desk, wins[i].id) && c->w > 0 && c->h > 0 && (!last || c->id > last->id)) {
			last = c;
		}
	}
	out[0] = 0;
	if (last && d) {
		snprintf(out, 48, "%.0f,%.0f,%.0f,%.0f", last->at[0] - (double)d->corner[0], last->at[1] - (double)d->corner[1], last->w, last->h);
	}
}

// Tells psl-spaced what only this side can know about wins[i]: once, when a dialog in it comes, goes or moves, and when psl-spaced is new.
static void
introduce(int i)
{
	struct more *m = &more[i];
	const struct sway_con *c = sway_con_find(m->con);
	const struct app *a = app_find(wins[i].app);
	if (!m->told || !c) {
		return; // it does not say that it has this window yet, or nobody knows whose it is
	}
	if (m->seen != c->id) {
		m->seen = c->id;
		m->law = law_of(c->pid);
	}
	char dialog[sizeof(m->dialog_told)] = "";
	if (strcmp(m->law, "none") != 0) {
		dialog_in(i, dialog);
	}
	if (strcmp(m->law, m->law_told ? m->law_told : "none") != 0 || strcmp(dialog, m->dialog_told) != 0) {
		m->law_told = m->law;
		copy_str(m->dialog_told, sizeof(m->dialog_told), dialog);
		struct sm_out *o = win_msg(&wins[i], "scroll");
		sm_str(o, "law", m->law);
		if (dialog[0]) {
			sm_str(o, "in", dialog);
		}
		ui_send(o);
	}
	if (a && a->fixed && !m->fixed_told) {
		m->fixed_told = true;
		send_win(&wins[i], "fixed", NULL);
	}
}

// Takes over what sway says about wins[i], and finds out whether it has come up.
static void
update(int i)
{
	struct win *w = &wins[i];
	struct more *m = &more[i];
	match_app(i);
	const struct sway_con *c = main_con(i);
	if (c && c->dialog && m->con && !sway_con_find(m->con)) {
		// The window has closed and has left something: the progress of a copy, say. There would only be black around it.
		ui_timer_stop(&m->close_timer);
		sway_command("[con_id=%ld] floating disable", c->id);
	}
	m->con = c ? c->id : 0;
	if (c) {
		copy_str(w->title, sizeof(w->title), c->title);
		match_app(i);
	}
	const struct sway_desk *d = sway_desk_find(w->id);
	if (!w->used && (c || ((w->visible || w->min) && !(d && d->cons == 0)))) {
		struct pair *p = pair_find(w->id);
		w->used = true;
		m->up_at = p && p->up ? -START_TIME : ui_now(); // up already: before this program was started
		w->order = ++uses;
		if (p && !p->up) {
			p->up = true;
			pairs_save();
			m->dialogs = 1; // what is there at the first look has come with it, and nobody knows of it
			if (!win_here(w)) {
				notes_elsewhere(w, false); // the user has gone somewhere else since it was opened
			}
		}
		app_opened(w->id);
	}
	introduce(i);
}

// The last dialog in the place of wins[i], after which the ones that come later have higher numbers.
static void
look_for_dialogs(int i)
{
	struct more *m = &more[i];
	long last = 1;
	for (int k = 0; k < sway_ncons; k++) {
		const struct sway_con *c = &sway_cons[k];
		last = c->dialog && c->id > last && c->id != m->con && !strcmp(c->desk, wins[i].id) ? c->id : last;
	}
	if (m->dialogs && last > m->dialogs && !win_here(&wins[i])) {
		notes_elsewhere(&wins[i], true);
	}
	m->dialogs = last > m->dialogs ? last : m->dialogs;
}

// No window is there to type into, because all are minimised or in another space (3.12): the keyboard must not stay with one of
// them. It may be with one that is only just coming up.
static void
rest_focus(void *data)
{
	(void)data;
	rest_timer = 0;
	if (sway_on() && sway_rest[0] && (focus_at[0] || sway_focus[0]) && !app_opening(sway_focus)) {
		focus_at[0] = sway_focus[0] = 0;
		sway_command("workspace \"%s\"", sway_rest);
	}
}

static void
give_focus(void)
{
	const struct win *w = NULL;
	for (int i = 0; i < MAX_WINS; i++) {
		w = more[i].known && wins[i].focus ? &wins[i] : w;
	}
	ui_timer_stop(&rest_timer);
	if (keys_held()) {
		return; // it is where no window is, and stays there
	}
	if (!w) {
		rest_timer = ui_timer(REST_WAIT, rest_focus, NULL);
	}
	const struct sway_desk *d = w && sway_on() ? sway_desk_find(w->id) : NULL;
	if (d && d->focus && strcmp(focus_at, w->id) != 0) {
		copy_str(focus_at, sizeof(focus_at), w->id);
		sway_command("[con_id=%ld] focus", d->focus);
	}
}

// At once, also while an application is opening: psl-desktopctl open goes back to where the keyboard was.
void
wins_rest(void)
{
	ui_timer_stop(&rest_timer);
	focus_at[0] = 0;
	if (sway_on() && sway_rest[0]) {
		sway_command("workspace \"%s\"", sway_rest);
	}
}

void
wins_wake(void)
{
	give_focus();
}

// The window that belongs to the same process as this one; when there are several, the one used last.
static const struct win *
sibling(const struct sway_con *c)
{
	const struct win *best = NULL;
	for (int i = 0; i < MAX_WINS; i++) {
		const struct sway_con *o = more[i].known ? sway_con_find(more[i].con) : NULL;
		if (o && o != c && o->pid == c->pid && (!best || wins[i].order > best->order)) {
			best = &wins[i];
		}
	}
	return best;
}

// a: its application, from: the window it has come from; both may be NULL.
static void
adopt(const struct sway_con *c, const struct app *a, const struct win *from)
{
	char id[32], size[32], con[24];
	struct job *j = job_slot(false);
	if (!j) {
		return;
	}
	wins_new_id(a ? a->id : "", id);
	struct sm_out *m = ui_msg("expect");
	sm_str(m, "id", id);
	if (from) {
		sm_str(m, "from", from->id);
	}
	if (from && from->space) {
		sm_int(m, "space", from->space);
	}
	ui_send(m);
	if (c->dialog) {
		double own[2];
		floats_wish(c, own); // it stays as big as it is
		snprintf(size, sizeof(size), "%.0fx%.0f", fmin(fmax(own[0], 320), MOST_W), fmin(fmax(own[1], 180), MOST_H));
	} else if (a) {
		snprintf(size, sizeof(size), "%dx%d", a->w, a->h);
	} else {
		bool same = from && from->w >= 64 && from->h >= 64;
		snprintf(size, sizeof(size), "%.0fx%.0f", same ? fmin(from->w, MOST_W) : 1280, same ? fmin(from->h, MOST_H) : 720);
	}
	snprintf(con, sizeof(con), "%ld", c->id);
	const char *argv[] = {"psl-desktopctl", "adopt", id, size, con, NULL};
	job_run(j, id, c->id, argv);
}

// The window psl-desktopctl open is waiting for: a program that is running already may open it anywhere.
static bool
awaited(const struct sway_con *c, const struct app *a)
{
	const char *id = a ? app_awaits(a->id) : NULL;
	struct sway_desk *d = id ? sway_desk_find(id) : NULL;
	if (!d || d->cons > 0) {
		return false;
	}
	sway_command("[con_id=%ld] move container to workspace desk-%s", c->id, id);
	d->cons++;
	return true;
}

// Another window of the same program is there, though psl-spaced may not have told of it yet.
static bool
has_company(const struct sway_con *c)
{
	for (int k = 0; k < sway_ncons; k++) {
		if (&sway_cons[k] != c && sway_cons[k].pid == c->pid) {
			return true;
		}
	}
	return false;
}

// Every ordinary window gets a place of its own, a dialog stays with the window it belongs to. sway puts new windows
// where the keyboard is: that may be the workspace of another application, or, when no window has it, the one with the
// picture for the headset, where nobody sees them.
static void
find_place(struct sway_con *c)
{
	int i = slot(c->desk);
	bool busy = !strcmp(c->app_id, "openxr"); // the picture itself
	for (int j = 0; j < MAX_JOBS; j++) {
		busy = busy || (jobs[j].state != J_FREE && jobs[j].con == c->id);
	}
	// It has come up just when its display was taken away: sway has moved it, with its workspace, to the first screen, in
	// front of the picture.
	const struct sway_desk *d = i < 0 ? sway_desk_find(c->desk) : NULL;
	bool lost = d && d->lost && !job_busy(c->desk);
	if (busy || (i >= 0 && more[i].con == c->id) || (d && !lost) || app_opening(c->desk)) {
		return; // on its way, or in its place, or not ours
	}
	if (lost) {
		sway_command("[app_id=\"^openxr$\"] focus; " PICTURE_BACK);
	}
	const struct win *kin = sibling(c);
	const struct sway_con *host = i >= 0 ? sway_con_find(more[i].con) : NULL;
	bool at_home = host && host->pid == c->pid;
	if (c->dialog) {
		if (!at_home && kin) {
			sway_command("[con_id=%ld] move container to workspace desk-%s", c->id, kin->id);
			copy_str(c->desk, sizeof(c->desk), kin->id); // so it is looked at in the right window
		}
		if (kin || (c->desk[0] && !lost) || has_company(c)) {
			return;
		}
		// The only window of its program: for sway every window with a fixed size is a dialog.
	}
	const struct app *a = app_of_app_id(c->app_id);
	a = a ? a : kin ? app_find(kin->app) : NULL;
	// While an application is starting, a window that belongs to nobody here may be moved by psl-desktopctl.
	if (!awaited(c, a) && (at_home || !app_opening(NULL)) && wins_room()) {
		adopt(c, a, kin ? kin : i >= 0 ? &wins[i] : NULL);
	}
}

/*
 * Places without a window are given back.
 */

static struct empty
{
	char id[32]; // "": free
	double due;  // when to give it back
	double wait; // so long after it was seen first
	bool seen;   // it is still empty
} empties[MAX_DESKS + MAX_WINS];
#define NEMPTIES ((int)(sizeof(empties) / sizeof(empties[0])))

static void
look_again(void *data)
{
	(void)data;
	look_timer = 0;
	sway_refresh();
}

static void
give_back(const char *id, double wait)
{
	struct empty *e = NULL;
	double now = ui_now();
	for (int i = 0; i < NEMPTIES && !(e && e->id[0]); i++) {
		if (!strcmp(empties[i].id, id) || (!e && !empties[i].id[0])) {
			e = &empties[i];
		}
	}
	if (!e) {
		return;
	}
	if (!e->id[0] && wait > 0 && win_find(id)) {
		send_win(win_find(id), "vacant", NULL); // so long its last picture stays
	}
	if (!e->id[0] || wait < e->wait) { // more is known about it by now
		copy_str(e->id, sizeof(e->id), id);
		e->due = now + wait;
		e->wait = wait;
	}
	e->seen = true;
	if (e->due <= now) {
		e->due = now + REAP_AGAIN;
		reap(id);
	}
}

// How long a place is left empty. known: it is one of wins[], or -1.
static double
grace(const char *id, int known)
{
	const struct pair *p = pair_find(id);
	if (known >= 0 && wins[known].used) {
		return ui_now() - more[known].up_at < START_TIME && !more[known].close_timer ? START_GRACE : 0;
	}
	// psl-spaced tells of a window when it has come up, and what this program was opening is over when this is asked.
	// Another place may have been made for a window that is still to come.
	return known >= 0 || (p && (p->up || p->ours)) ? EMPTY_GRACE : OPEN_LIMIT;
}

static void
reap_empty(void)
{
	for (int i = 0; i < MAX_WINS; i++) {
		const struct win *w = &wins[i];
		// A window without a workspace desk-* is somebody else's, unless its output has gone.
		if (more[i].known && !sway_desk_find(w->id) && w->output[0] && !sway_has_output(w->output) && !app_opening(w->id)) {
			give_back(w->id, grace(w->id, i));
		}
	}
	for (int k = 0; k < sway_ndesks; k++) {
		const char *id = sway_desks[k].id;
		if (sway_desks[k].cons == 0 && !app_opening(id)) {
			give_back(id, grace(id, slot(id)));
		}
	}
	double next = INFINITY;
	for (int i = 0; i < NEMPTIES; i++) {
		if (!empties[i].seen) {
			empties[i].id[0] = 0;
		} else {
			next = fmin(next, empties[i].due);
		}
		empties[i].seen = false;
	}
	ui_timer_stop(&look_timer);
	if (isfinite(next)) {
		look_timer = ui_timer(fmax(next - ui_now(), 0) + 0.01, look_again, NULL);
	}
}

// psl-spaced has told all its windows, and sway as well.
static bool
all_known(void)
{
	return ui_connected() && !hello_timer && sway_on();
}

// What an earlier session has left in the file, and what an opening has that came to nothing.
static void
forget_unused(void)
{
	for (int i = npairs - 1; i >= 0; i--) {
		const char *id = pairs[i].win;
		if (slot(id) < 0 && !sway_desk_find(id) && !app_opening(id) && !job_busy(id)) {
			wins_forget_id(id);
		}
	}
}

void
wins_tree(void)
{
	note_state();
	for (int i = 0; i < MAX_WINS; i++) {
		if (more[i].known) {
			bring_back(i);
			update(i);
			look_for_dialogs(i);
			// The application asks something before it closes: nobody may miss that, and nothing else has to be asked.
			if (more[i].close_timer && asks_itself(i)) {
				ui_timer_stop(&more[i].close_timer);
				if (!wins[i].visible && win_here(&wins[i])) {
					win_raise(&wins[i], NULL);
				}
			}
			if (more[i].to_close) {
				more[i].to_close = false;
				more[i].con ? win_close(&wins[i]) : reap(wins[i].id);
			}
		}
	}
	for (struct question *q = asked, *next; q; q = next) {
		next = q->next;
		if (!sway_con_find(q->con)) {
			dialog_withdraw(q); // it has closed after all
		}
	}
	if (strcmp(sway_focus, focus_at) != 0 && !app_opening(NULL)) {
		focus_at[0] = 0; // sway has given the keyboard to something else, for example when a window was closed
	}
	give_focus();
	if (all_known()) {
		for (int k = 0; k < sway_ncons; k++) {
			find_place(&sway_cons[k]);
		}
		reap_empty();
		forget_unused();
	}
	floats_tree();
	tell_changes();
}

void
wins_titles(void)
{
	note_state();
	for (int i = 0; i < MAX_WINS; i++) {
		const struct sway_con *c = more[i].known ? sway_con_find(more[i].con) : NULL;
		if (c) {
			copy_str(wins[i].title, sizeof(wins[i].title), c->title);
		}
	}
	tell_changes();
}

/*
 * What psl-spaced says.
 */

static void
drop(int i)
{
	ui_timer_stop(&more[i].close_timer);
	if (!strcmp(focus_at, wins[i].id)) {
		focus_at[0] = 0;
	}
	memset(&wins[i], 0, sizeof(wins[i]));
	memset(&more[i], 0, sizeof(more[i]));
}

static void
hello_over(void *data)
{
	(void)data;
	hello_timer = 0;
	note_state();
	for (int i = 0; i < MAX_WINS; i++) {
		if (more[i].known && !more[i].told) {
			drop(i);
		}
	}
	tell_changes();
	sway_refresh(); // now everything can be compared
}

static void
on_hello(void)
{
	for (int i = 0; i < MAX_WINS; i++) {
		more[i].told = more[i].fixed_told = false;
		more[i].law_told = NULL;
	}
	ui_timer_stop(&hello_timer);
	hello_timer = ui_timer(HELLO_WAIT, hello_over, NULL);
	shell_changed(CH_WINS);
}

static void
on_window(const struct sm_msg *m)
{
	const char *id = sm_get_or(m, "id", "");
	int i = slot(id);
	bool fresh = i < 0;
	for (int k = 0; i < 0 && word_ok(id, sizeof(wins[0].id)) && k < MAX_WINS; k++) {
		if (!more[k].known) {
			i = k;
			more[k].known = true;
			copy_str(wins[k].id, sizeof(wins[k].id), id);
		}
	}
	if (i < 0) {
		fprintf(stderr, "psl-shell: window %.40s is left out\n", id);
		return;
	}
	struct win *w = &wins[i];
	bool focus = sm_int_or(m, "focus", 0) != 0;
	double width = sm_num_or(m, "w", 0), height = sm_num_or(m, "h", 0);
	more[i].told = true;
	const char *output = sm_get_or(m, "output", "");
	copy_str(w->output, sizeof(w->output), word_ok(output, sizeof(w->output)) ? output : "");
	w->w = isfinite(width) && width > 0 ? width : w->w;
	w->h = isfinite(height) && height > 0 ? height : w->h;
	w->visible = sm_int_or(m, "visible", 0) != 0;
	w->min = sm_int_or(m, "min", 0) != 0;
	w->locked = sm_int_or(m, "locked", 0) != 0;
	w->only = sm_int_or(m, "only", 0) != 0;
	w->space = sm_int_or(m, "space", 0);
	const char *host = sm_get_or(m, "host", "");
	copy_str(w->host, sizeof(w->host), word_ok(host, sizeof(w->host)) ? host : "");
	w->seat = sm_int_or(m, "seat", 0);
	w->stacked = sm_int_or(m, "stacked", 0) != 0;
	if (w->space && !space_find(w->space)) { // nobody could get there
		w->space = space_default()->id;
		win_to_space(w, w->space);
	}
	update(i);
	if (fresh) {
		sway_refresh(); // its program may have opened a dialog somewhere else in the meantime, or be gone already
	}
	if (focus && !w->focus) {
		for (int k = 0; k < MAX_WINS; k++) {
			wins[k].focus = false;
		}
		w->order = ++uses;
		keyboard_window_focused(w, sm_int_or(m, "pinched", 0) != 0);
	}
	w->focus = focus;
	give_focus();
}

static void
on_resize(const struct sm_msg *m)
{
	int i = slot(sm_get_or(m, "id", ""));
	double w = sm_num_or(m, "w", 0), h = sm_num_or(m, "h", 0);
	if (i < 0 || !(w >= 64 && w <= 8192 && h >= 64 && h <= 8192)) {
		return;
	}
	w = fmin(w, MOST_W);
	h = fmin(h, MOST_H);
	if (wins[i].output[0]) {
		sway_command("output %s mode %.0fx%.0f", wins[i].output, w, h);
		sway_refresh(); // its dialogs have to fit (floats.c); sway tells nobody of this change
	}
	struct app *a = app_find(wins[i].app);
	if (a && !strcmp(sm_get_or(m, "phase", ""), "end")) {
		app_sized(a, (int)lround(w), (int)lround(h));
	}
}

bool
wins_message(const struct sm_msg *m)
{
	if (!strcmp(m->verb, "hello")) {
		on_hello();
		return false; // others want it too
	}
	note_state();
	if (!strcmp(m->verb, "window")) {
		on_window(m);
	} else if (!strcmp(m->verb, "gone")) {
		int i = slot(sm_get_or(m, "id", ""));
		if (i >= 0) {
			wins_forget_id(wins[i].id);
			drop(i);
		}
	} else if (!strcmp(m->verb, "resize")) {
		on_resize(m);
	} else {
		return false;
	}
	tell_changes();
	return !strcmp(m->verb, "window"); // the lessons want to know of the others
}

/*
 * The part.
 */

static void
start(void)
{
	pairs_load();
	sway_start();
}

static void
changed(unsigned what)
{
	if (what & CH_APPS) {
		note_state();
		for (int i = 0; i < MAX_WINS; i++) {
			if (more[i].known) {
				match_app(i);
			}
		}
		tell_changes();
	}
}

// The one that has the focus, also when sway has not said yet that something stands in its place: win_close() waits for that.
static struct win *
to_close(void)
{
	for (int i = 0; i < MAX_WINS; i++) {
		if (more[i].known && wins[i].focus) {
			return &wins[i];
		}
	}
	return NULL;
}

// minimise, close-window, only: the window that has the focus
static bool
command(int argc, char **argv)
{
	bool min = !strcmp(argv[0], "minimise"), only = !strcmp(argv[0], "only");
	if (argc != 1 || (!min && !only && strcmp(argv[0], "close-window") != 0)) {
		return false;
	}
	struct win *w = min || only ? win_focused() : to_close();
	if (w && min) {
		win_minimise(w);
	} else if (w && !only) {
		win_close(w);
	} else if (w && !shell_front()) { // behind an open panel nobody would see what it does
		win_only(w);
	}
	return true;
}

const struct part part_wins = {.name = "wins", .start = start, .changed = changed, .command = command};
