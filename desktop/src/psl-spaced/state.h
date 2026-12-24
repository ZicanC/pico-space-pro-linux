// SPDX-License-Identifier: BSL-1.0
/*
 * state - what the spatial shell keeps for the next start of psl-spaced (8.9). This program ends together with the runtime, and
 * the user is to find everything as it was. Both files are in $XDG_RUNTIME_DIR/psl-desktop, and count as long as the same
 * compositor is running: "session PID" is its process id.
 *
 *   shell-state: the spaces and where the windows stand. Written at the end of the frame in which something of it has changed.
 *
 *     around NAME IMMERSION               what is around the user (6.6): with it at once, its front is not taken anew
 *     space N                             the space the user is in; 0: psl-shell has not said its number yet
 *     stand N X Y Z YAW FRONT [X Y Z YAW] a space: the place its windows are arranged for (6.4), the front of the other
 *                                         surroundings there (6.6), where the head was when the user left, and its yaw
 *     window ID OUTPUT X Y Z QX QY QZ QW WIDTH W H MIN LOCKED SPACE
 *                                         the one used last at the end. WIDTH: metres it would have at k = 1 (2.2), so that it
 *                                         does not matter which window size is set when it is read; 0: it has not come up yet
 *     group ID HOST SEAT STACKED X Y Z    this window belongs to the group of HOST (3.13), and what that is arranged around
 *
 *   shell-mode: who may see all that (6.8, 6.9). Written at once, before psl-shell is told; while that does not work there is
 *   none. The scripts of the session read it as well: what the real keyboard may do goes by it.
 *
 *     mode none|open|shut|setup           none: nobody has said it yet in this session
 *     worn ON SINCE DUE                   whether the headset is worn, -1: nobody has ever said; since when it is not, ns of
 *                                         CLOCK_BOOTTIME; 1: it has not been locked for that yet
 *     lock_after S                        that long it stays open then; -1: for ever, there is no PIN
 *
 * Included by shell.h.
 */

// A file is replaced as a whole: whoever reads it finds the old one or the new one.
static FILE *
sh_file_begin(const char *path)
{
	char tmp[300];
	snprintf(tmp, sizeof(tmp), "%s.tmp", path);
	FILE *f = fopen(tmp, "w");
	if (f) {
		fprintf(f, "session %ld\n", sh.session);
	}
	return f;
}

static bool
sh_file_end(FILE *f, const char *path)
{
	char tmp[300];
	snprintf(tmp, sizeof(tmp), "%s.tmp", path);
	bool ok = f && !ferror(f);
	ok = f && fclose(f) == 0 && ok;
	if (ok && rename(tmp, path) == 0) {
		return true;
	}
	logmsg("shell: cannot write %s: %s", path, strerror(errno));
	return false;
}

/*
 * The mode, and whether the headset is worn.
 */

// This clock goes on while the machine sleeps.
static int64_t
sh_boot(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_BOOTTIME, &ts);
	return ts_ns(ts);
}

// There is no room for a new file, but there is where the old one stands. What is locked now would be open after a restart
// otherwise.
static bool
sh_mode_over(const char *text)
{
	FILE *f = fopen(sh.mode_path, "r+");
	if (!f) {
		return false;
	}
	fprintf(f, "session %ld\n%s%64s\n", sh.session, text, ""); // the blanks: the old text may have been longer
	return fclose(f) == 0;
}

static void
sh_mode_save(void) // what has not worked is tried again; until then the mode counts all the same
{
	const struct sh_watch *w = &sh.watch;
	if (!memcmp(w, &sh.watch_saved, sizeof(*w)) || sh_mono() < sh.watch_ns) {
		return;
	}
	char text[128];
	snprintf(text, sizeof(text), "mode %s\nworn %d %lld %d\nlock_after %d\n", w->said ? sc_mode_name(w->mode) : "none", w->worn,
	         (long long)w->off_ns, w->due, w->lock_after);
	FILE *f = sh_file_begin(sh.mode_path);
	if (f) {
		fputs(text, f);
	}
	if (sh_file_end(f, sh.mode_path) || sh_mode_over(text)) {
		memcpy(&sh.watch_saved, w, sizeof(*w));
	} else {
		unlink(sh.mode_path); // it may say that it is open. Without it the next run begins as in a new session: with the PIN
		memset(&sh.watch_saved, 0xff, sizeof(sh.watch_saved));
		sh.watch_ns = sh_mono() + SH_MODE_AGAIN_MS * SH_MS;
	}
}

static void
sh_mode_load(void)
{
	struct sh_watch *w = &sh.watch;
	FILE *f = fopen(sh.mode_path, "r");
	char line[128], name[16];
	long session = -1;
	while (f && fgets(line, sizeof(line), f)) {
		long long off;
		int worn, due, after;
		if (sscanf(line, "session %ld", &session) == 1 || session != sh.session) {
			continue;
		}
		if (sscanf(line, "mode %15s", name) == 1 && sc_mode_from_name(name) >= 0) {
			w->mode = (enum sc_mode)sc_mode_from_name(name);
			w->said = true;
		} else if (sscanf(line, "worn %d %lld %d", &worn, &off, &due) == 3 && worn >= -1 && worn <= 1) {
			w->worn = worn;
			w->off_ns = off;
			w->due = worn == 0 && due;
		} else if (sscanf(line, "lock_after %d", &after) == 1 && after >= -1) {
			w->lock_after = after;
		}
	}
	if (f) {
		fclose(f);
	}
	sc_set_mode(&sh.core, w->mode);
	memset(&sh.watch_saved, 0xff, sizeof(sh.watch_saved)); // written once more in any case: the old one may be of another session
	sh_mode_save();
}

static void
sh_tell_mode(void)
{
	if (sh.greeted) {
		sm_str(sh_msg("mode"), "name", sc_mode_name(sh.core.mode));
		sh_send();
	}
}

static void
sh_mode_to(enum sc_mode mode)
{
	struct sh_watch *w = &sh.watch;
	if (w->said && w->mode == mode) {
		return;
	}
	logmsg("shell: the mode is %s", sc_mode_name(mode));
	w->said = true;
	w->mode = mode;
	sc_set_mode(&sh.core, mode);
	sh_mode_save();
	sh_tell_mode();
	sh_drain();
}

// Locks the headset when it has been off for long enough at this moment of sh_boot(). Asked for now only when all that has been
// said is heard: after a while without a frame it may have been put on again in time. While it is locked that stays due: the PIN
// may be right and still being compared.
static void
sh_lock_when_due(int64_t at)
{
	struct sh_watch *w = &sh.watch;
	if (w->due && w->mode != SC_MODE_SHUT && w->lock_after >= 0 && at - w->off_ns >= w->lock_after * (1000 * SH_MS)) {
		w->due = false;
		sh_mode_to(SC_MODE_SHUT);
		sh_mode_save();
	}
}

// Somebody has put the headset on, or taken it off.
static void
sh_worn(bool on, int64_t at)
{
	struct sh_watch *w = &sh.watch;
	int before = w->worn;
	if (on) {
		sh_lock_when_due(at); // also when there has been no frame since then
		w->due = false;
	} else {
		w->due = before == 0 ? w->due : true; // once for every time
		w->off_ns = before == 0 && w->off_ns < at ? w->off_ns : at;
	}
	w->worn = on;
	sh_mode_save();
	if (sh.greeted && before != w->worn) {
		sm_int(sh_msg("worn"), "on", on);
		sh_send();
	}
}

/*
 * The spaces and the windows.
 */

static void
sh_state_now(struct sh_state *s)
{
	const struct sc *c = &sh.core;
	int order[MAX_WINDOWS];
	memset(s, 0, sizeof(*s)); // it is compared as a whole
	s->scenery = sh_around.scenery;
	s->immersion = c->immersion;
	s->space = sh.named ? c->space : 0;
	s->nwindows = sh_by_use(order);
	for (int i = 0; i < s->nwindows; i++) {
		const struct sc_node *n = &c->nodes[order[i]];
		struct sh_place *p = &s->windows[i];
		snprintf(p->id, sizeof(p->id), "%s", n->id);
		snprintf(p->output, sizeof(p->output), "%s", sh.nodes[order[i]].win.w->output_name);
		memcpy(p->p, n->pose.p, sizeof(p->p));
		memcpy(p->q, n->pose.q, sizeof(p->q));
		p->width = n->placed ? n->w_dp * n->mpdp * n->k : 0;
		p->w = (int)lround(n->w_dp);
		p->h = (int)lround(n->h_dp);
		p->min = n->min;
		p->locked = n->locked;
		p->space = n->space;
		if (n->host >= 0) {
			snprintf(p->host, sizeof(p->host), "%s", c->nodes[n->host].id);
			p->seat = n->seat;
			p->stacked = n->stacked;
			memcpy(p->centre, n->centre, sizeof(p->centre));
		}
	}
	for (int i = 1; i <= SC_MAX_SPACE; i++) {
		const struct sc_stand *a = &c->stand[i];
		struct sh_stand *b = &s->stands[i];
		if (!a->known) {
			continue;
		}
		b->known = true;
		memcpy(b->p, a->origin.p, sizeof(b->p));
		b->yaw = sc_yaw_deg(a->origin.q);
		b->front = i == c->space ? c->front : a->front;
		b->left = a->left;
		if (a->left) {
			memcpy(b->left_at, a->left_p, sizeof(a->left_p));
			b->left_at[3] = a->left_yaw;
		}
	}
}

static void
sh_state_save(void)
{
	static struct sh_state now;
	static int64_t again_ns; // after a failure
	const struct sc_press *press = &sh.core.press;
	if (sh.nrestore > 0 || (press->active && (press->is_move || press->is_resize)) || sh_mono() < again_ns) {
		return; // not everybody is back; or the hand is still moving it
	}
	sh_state_now(&now);
	if (!memcmp(&now, &sh.saved, sizeof(now))) {
		return;
	}
	FILE *f = sh_file_begin(sh.state_path);
	if (f) {
		fprintf(f, "around %s %.9g\nspace %d\n", now.scenery < 0 ? "none" : env_info(now.scenery)->id, now.immersion, now.space);
	}
	for (int i = 1; f && i <= SC_MAX_SPACE; i++) {
		const struct sh_stand *s = &now.stands[i];
		if (s->known) {
			fprintf(f, "stand %d %.9g %.9g %.9g %.9g %.9g", i, s->p[0], s->p[1], s->p[2], s->yaw, s->front);
			fprintf(f, s->left ? " %.9g %.9g %.9g %.9g\n" : "\n", s->left_at[0], s->left_at[1], s->left_at[2], s->left_at[3]);
		}
	}
	for (int i = 0; f && i < now.nwindows; i++) {
		const struct sh_place *p = &now.windows[i];
		fprintf(f, "window %s %s %.9g %.9g %.9g %.9g %.9g %.9g %.9g %.9g %d %d %d %d %d\n", p->id, p->output, p->p[0], p->p[1], p->p[2],
		        p->q[0], p->q[1], p->q[2], p->q[3], p->width, p->w, p->h, p->min, p->locked, p->space);
	}
	for (int i = 0; f && i < now.nwindows; i++) {
		const struct sh_place *p = &now.windows[i];
		if (p->host[0]) {
			fprintf(f, "group %s %s %d %d %.9g %.9g %.9g\n", p->id, p->host, p->seat, p->stacked, p->centre[0], p->centre[1], p->centre[2]);
		}
	}
	if (sh_file_end(f, sh.state_path)) {
		memcpy(&sh.saved, &now, sizeof(now));
	} else {
		again_ns = sh_mono() + SH_SAVE_AGAIN_MS * SH_MS;
	}
}

static int sh_window_node(const struct window *w);
static struct window *sh_window_add(const char *id, const char *output);
static void sh_window_remove(struct window *w);

// One line of the file.
static void
sh_state_line(const char *line)
{
	struct sh_place p = {.width = 0};
	struct sh_stand s = {.known = false};
	int n, min, locked, stacked;
	double immersion;
	if (sscanf(line, "around %31s %lf", p.id, &immersion) == 2) {
		sh_around.scenery = env_find(p.id);
		sc_set_scenery(&sh.core, sh_around.scenery >= 0);
		sc_set_immersion(&sh.core, immersion);
		return;
	}
	if (sscanf(line, "space %d", &n) == 1 && n >= 1 && n <= SC_MAX_SPACE) {
		sc_space_name(&sh.core, n);
		sh.named = true;
		return;
	}
	n = 0;
	int count = sscanf(line, "stand %d %lf %lf %lf %lf %lf %lf %lf %lf %lf", &n, &s.p[0], &s.p[1], &s.p[2], &s.yaw, &s.front,
	                   &s.left_at[0], &s.left_at[1], &s.left_at[2], &s.left_at[3]);
	if (count == 6 || count == 10) {
		sc_set_stand(&sh.core, n, s.p, s.yaw, s.front, count == 10 ? s.left_at : NULL);
		return;
	}
	if (sh.nrestore < MAX_WINDOWS &&
	    sscanf(line, "window %31s %63s %lf %lf %lf %lf %lf %lf %lf %lf %d %d %d %d %d", p.id, p.output, &p.p[0], &p.p[1], &p.p[2],
	           &p.q[0], &p.q[1], &p.q[2], &p.q[3], &p.width, &p.w, &p.h, &min, &locked, &p.space) == 15 &&
	    id_ok(p.id) && !window_find(p.id)) {
		struct window *w = sh_window_add(p.id, p.output);
		if (w) {
			sc_window_space(&sh.core, sh_window_node(w), p.space);
			p.min = min;
			p.locked = locked;
			logmsg("window %s: attached to %s (from the last run)", p.id, p.output);
			sh.restore.windows[sh.nrestore++] = p;
		}
		return;
	}
	if (sscanf(line, "group %31s %31s %d %d %lf %lf %lf", p.id, p.host, &p.seat, &stacked, &p.centre[0], &p.centre[1], &p.centre[2]) == 7) {
		for (int i = 0; i < sh.nrestore; i++) {
			struct sh_place *to = &sh.restore.windows[i];
			if (!strcmp(to->id, p.id)) {
				snprintf(to->host, sizeof(to->host), "%s", p.host);
				to->seat = p.seat;
				to->stacked = stacked;
				memcpy(to->centre, p.centre, sizeof(to->centre));
			}
		}
	}
}

// Reads what the last run has left. The windows are there from now on, but they do not stand anywhere yet.
static void
sh_state_load(void)
{
	FILE *f = fopen(sh.state_path, "r");
	char line[512];
	long session = -1;
	while (f && fgets(line, sizeof(line), f)) {
		if (sscanf(line, "session %ld", &session) != 1 && session == sh.session) {
			sh_state_line(line);
		}
	}
	if (f) {
		fclose(f);
	}
}

static int
sh_restored(const char *id) // the node of a window that is back, or -1
{
	int n = sc_node_find(&sh.core, id);
	return sh_is_window(n) && sh.core.nodes[n].placed ? n : -1;
}

// The groups, when all that will come back is there. Without its main window, another one takes the place of that (3.13).
static void
sh_restore_groups(int count)
{
	const struct sh_place *all = sh.restore.windows;
	for (int i = 0; i < count; i++) {
		const struct sh_place *p = &all[i];
		int n = sh_restored(p->id), host = sh_restored(p->host);
		for (int k = 0; p->host[0] && host < 0 && k < count; k++) {
			if (!strcmp(all[k].host, p->host) && all[k].seat == (p->stacked ? 1 : -1)) {
				host = sh_restored(all[k].id);
			}
		}
		if (p->host[0] && n >= 0 && host >= 0 && n != host) {
			sc_window_seat(&sh.core, n, host, p->seat, p->stacked, p->centre);
		}
	}
}

// Puts all windows of the last run back at once, in the order in which they were used: the last one gets the focus.
static void
sh_restore(void)
{
	bool late = sh_mono() > sh.restore_ns;
	for (int i = 0; i < sh.nrestore; i++) {
		const struct window *w = window_find(sh.restore.windows[i].id);
		if (w && w->out && !w->pixels && !late) {
			return;
		}
	}
	int count = sh.nrestore;
	sh.nrestore = 0;
	for (int i = 0; i < count; i++) {
		const struct sh_place *p = &sh.restore.windows[i];
		struct window *w = window_find(p->id);
		if (w && !w->out) {
			logmsg("window %s: output %s is gone", w->id, w->output_name);
			sh_window_remove(w);
		}
		if (!w || !w->pixels || !(p->width > 0)) {
			continue; // gone, or it has to come up like a new one
		}
		int n = sh_window_node(w);
		struct sc_pose pose;
		memcpy(pose.p, p->p, sizeof(pose.p));
		memcpy(pose.q, p->q, sizeof(pose.q));
		sc_node_size(&sh.core, n, p->w, p->h);
		sc_window_set(&sh.core, n, &pose, p->width / sc_kind_k(&sh.core, SC_WINDOW));
		sc_window_lock(&sh.core, n, p->locked);
		if (p->min) {
			sc_window_min(&sh.core, n, true);
		}
		sh_drain();
	}
	sh_restore_groups(count);
	sh_drain();
}
