// SPDX-License-Identifier: BSL-1.0
/*
 * lock.c - the PIN and the pad on which it is typed (desktop/docs/05-shell.md 6.9, 9.12).
 *
 * What is typed stays in here and in the thread that compares it, for as long as it is needed. It gets into no message, no
 * line for the log and no name of a region that is pressed: psl-spaced keeps the names of these keys to itself, too (8.6).
 */
#define _GNU_SOURCE
#include "shell.h"
#include "typing.h"

#include <crypt.h>
#include <errno.h>
#include <fcntl.h>
#include <glib/gstdio.h>
#include <math.h>
#include <pwd.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

#define DIGITS 4
#define FREE 4       // so many wrong ones cost nothing
#define MOST 9999    // so many are counted
#define FIRST_WAIT 30.0
#define SHAKE 0.4    // s
#define IDLE 10.0    // s without a key: what has been typed is cleared, and it says how to press a key without hands

/*
 * The files. All of this runs in a thread: it waits for the disk, and the comparison is slow on purpose.
 */

static char folder[512], pin_file[600], tries_file[600];

enum verdict
{
	RIGHT,
	WRONG,
	BROKEN, // there is a file, but no PIN can be read from it
	GONE,   // there is no file
};

static struct job // one at a time
{
	enum task
	{
		CHECK,
		REMOVE, // when it is right
		SAVE,
	} what;
	char digits[DIGITS + 1];
	int turn;  // of the pad that began it
	int tries; // wrong ones in a row, before and after it
	// What has come of it:
	enum verdict verdict;
	bool counted; // the try was on the disk before anything was compared
	int error;    // of what could not be written, or 0
} job;

static void
find_files(void)
{
	config_path(pin_file, sizeof(pin_file), "pin");
	config_path(tries_file, sizeof(tries_file), "pin-tries");
	config_path(folder, sizeof(folder), "");
}

static bool
none(int error)
{
	return error == ENOENT || error == ENOTDIR;
}

// RIGHT: the hash is there, whatever it is worth
static enum verdict
read_hash(const char *path, char hash[CRYPT_OUTPUT_SIZE])
{
	char *text = read_file(path, 4096), *line = text;
	if (!text) {
		return none(errno) ? GONE : BROKEN;
	}
	while (line && strncmp(line, "hash=", 5) != 0) {
		line = strchr(line, '\n');
		line = line ? line + 1 : NULL;
	}
	size_t n = line ? strcspn(line + 5, "\r\n") : 0;
	bool ok = n > 0 && n < CRYPT_OUTPUT_SIZE;
	if (ok) {
		memcpy(hash, line + 5, n);
		hash[n] = 0;
	}
	free(text);
	return ok ? RIGHT : BROKEN;
}

static enum verdict
compare(const char *digits, const char *hash)
{
	void *room = NULL;
	int size = 0;
	const char *got = crypt_ra(digits, hash, &room, &size);
	size_t n = strlen(hash);
	enum verdict v = BROKEN; // the hash for the same salt is always as long: the file was cut off
	if (got && got[0] != '*' && strlen(got) == n) {
		volatile unsigned char differs = 0; // looks at all of it, so that the time says nothing
		for (size_t i = 0; i < n; i++) {
			differs |= (unsigned char)(got[i] ^ hash[i]);
		}
		v = differs ? WRONG : RIGHT;
	}
	if (room) {
		explicit_bzero(room, (size_t)size);
		free(room);
	}
	return v;
}

static int
read_tries(void)
{
	char *text = read_file(tries_file, 64);
	int n = FREE + 1; // nobody gets rid of the wait by spoiling the file
	if (!text) {
		return none(errno) ? 0 : n;
	}
	if (sscanf(text, "tries=%d", &n) != 1 || n < 0 || n > MOST) {
		n = FREE + 1;
	}
	free(text);
	return n;
}

// It always has the same size and stays in its place: that works also when the disk is full.
static int
write_tries(int n)
{
	char text[16];
	int len = snprintf(text, sizeof(text), "tries=%04d\n", n < MOST ? n : MOST);
	int fd = open(tries_file, O_WRONLY | O_CREAT | O_CLOEXEC, 0600), error = 0;
	if (fd < 0) {
		return errno;
	}
	errno = EIO; // for a write that is cut short
	if (pwrite(fd, text, (size_t)len, 0) != len || fdatasync(fd) != 0) {
		error = errno;
	}
	close(fd);
	return error;
}

static void
check(void)
{
	char hash[CRYPT_OUTPUT_SIZE];
	int on_disk = read_tries(), before = on_disk > job.tries ? on_disk : job.tries;
	job.tries = before;
	job.verdict = read_hash(pin_file, hash);
	if (job.verdict != RIGHT) {
		return;
	}
	job.counted = write_tries(before + 1) == 0; // before it is compared: pulling out the battery does not help
	job.verdict = compare(job.digits, hash);
	if (job.verdict == WRONG) {
		job.tries = before + 1;
	} else {
		job.tries = job.verdict == RIGHT ? 0 : before;
		if (write_tries(job.tries) != 0 && job.verdict == RIGHT) {
			unlink(tries_file); // a full disk leaves an empty one, and whoever has typed the right PIN would wait the next time
		}
	}
}

static void
sync_folder(void)
{
	int fd = open(folder, O_RDONLY | O_DIRECTORY | O_CLOEXEC);
	if (fd >= 0) {
		fsync(fd);
		close(fd);
	}
}

static int
write_secret(const char *path, const char *text)
{
	int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0600), error = 0;
	if (fd < 0) {
		return errno;
	}
	size_t n = strlen(text);
	errno = ENOSPC; // for a write that is cut short
	if (fchmod(fd, 0600) != 0 || write(fd, text, n) != (ssize_t)n || fsync(fd) != 0) { // it may have been there already
		error = errno;
	}
	return close(fd) != 0 && !error ? errno : error;
}

// Until the very last step the old PIN counts.
static int
save(const char *digits)
{
	char temporary[sizeof(pin_file) + 8], text[CRYPT_OUTPUT_SIZE + 8], hash[CRYPT_OUTPUT_SIZE];
	void *room = NULL;
	int size = 0;
	errno = EINVAL;
	char *salt = crypt_gensalt_ra(NULL, 0, NULL, 0);
	const char *made = salt ? crypt_ra(digits, salt, &room, &size) : NULL;
	int error = made && made[0] != '*' ? 0 : errno;
	snprintf(text, sizeof(text), "hash=%s\n", error ? "" : made);
	free(salt);
	if (room) {
		explicit_bzero(room, (size_t)size);
		free(room);
	}
	g_mkdir_with_parents(folder, 0755);
	snprintf(temporary, sizeof(temporary), "%s.new", pin_file);
	error = error ? error : write_tries(0); // it is there from now on, and has its place on the disk
	error = error ? error : write_secret(temporary, text);
	if (!error && (read_hash(temporary, hash) != RIGHT || compare(digits, hash) != RIGHT)) {
		error = EIO;
	}
	if (!error && rename(temporary, pin_file) != 0) {
		error = errno;
	}
	if (error) {
		unlink(temporary);
	} else {
		sync_folder();
	}
	return error;
}

static void
work(void *data)
{
	(void)data;
	if (job.what == SAVE) {
		job.error = save(job.digits);
	} else {
		check();
	}
	explicit_bzero(job.digits, sizeof(job.digits));
	if (job.what == REMOVE && job.verdict == RIGHT) {
		job.error = unlink(pin_file) == 0 || none(errno) ? 0 : errno;
		if (!job.error) {
			unlink(tries_file);
			sync_folder();
		}
	}
}

/*
 * What the pad is there for, and how far it is.
 */

static enum use
{
	NOTHING,
	UNLOCK,
	SET,
	CHANGE,
	TAKE_AWAY,
} use;

static enum step
{
	NO_WAY_IN, // a page before the first PIN: nobody could help who has forgotten it
	PRESENT,   // the PIN that counts now
	NEW,
	AGAIN,
} step;

static enum trouble
{
	FINE,
	NOT_RIGHT,
	DAMAGED,
	DIFFERENT,
	FAILED,
} trouble; // is written instead of the question, until the next digit

static char typed[DIGITS + 1], first[DIGITS + 1];
static int ndigits; // dots that are filled. typed is wiped before they are
static int reason;  // with FAILED: an errno
static bool hinted;
static int turn; // counts what the pad was opened for: something that ends later may not be for it any more
static bool busy;
static bool had; // there was a PIN when the others were told last

static int tries;         // wrong ones in a row
static double wait_until; // CLOCK_BOOTTIME: it goes on while the device sleeps
static double shaking;    // since when, or 0
static int idle_timer, wait_timer, shake_timer, drop_timer;

static struct panel pad;

static double
boot_now(void)
{
	struct timespec t;
	clock_gettime(CLOCK_BOOTTIME, &t);
	return (double)t.tv_sec + 1e-9 * (double)t.tv_nsec;
}

static double
to_wait(void) // s, 0: no digit has to
{
	return fmax(wait_until - boot_now(), 0);
}

bool
lock_has_pin(void)
{
	if (!pin_file[0]) {
		find_files();
	}
	return !ui_offline && (access(pin_file, F_OK) == 0 || !none(errno));
}

static void
clear_typed(void)
{
	explicit_bzero(typed, sizeof(typed));
	ndigits = 0;
}

static void
forget(void)
{
	clear_typed();
	explicit_bzero(first, sizeof(first));
}

static bool
digits_count(void) // now
{
	return !busy && !shaking && step != NO_WAY_IN && to_wait() <= 0;
}

static void
idle(void *data)
{
	(void)data;
	idle_timer = 0;
	if (busy) {
		return; // it begins again when that has an end
	}
	clear_typed(); // half a PIN of somebody else must not spoil the next one
	hinted = true;
	trouble = trouble == NOT_RIGHT || trouble == DIFFERENT ? FINE : trouble;
	panel_redraw(&pad);
}

static void
idle_again(void)
{
	ui_timer_stop(&idle_timer);
	idle_timer = ui_timer(IDLE, idle, NULL);
}

// The wait begins that belongs to so many wrong ones (6.9). counted: they are still known when the battery has been out
static void
wait_begin(bool counted)
{
	static const double row[] = {1, 2, 4, 10, 30, 60};
	const char *other = getenv("PSL_SHELL_PIN_WAIT");
	const double shortest = other && atof(other) > 0 ? atof(other) : FIRST_WAIT;
	int i = tries - FREE - 1;
	wait_until = i < 0 && counted ? 0 : boot_now() + shortest * row[i < 0 ? 0 : i < 6 ? i : 5];
}

// While the pad is there: comes whenever what is written changes, every second at the end and every minute before that.
static void
wait_tick(void *data)
{
	(void)data;
	double left = to_wait(), unit = left > 60 ? 60 : 1;
	ui_timer_stop(&wait_timer);
	if (left > 0) {
		wait_timer = ui_timer(left - unit * (ceil(left / unit) - 1) + 0.001, wait_tick, NULL);
	} else {
		trouble = trouble == NOT_RIGHT ? FINE : trouble;
		idle_again();
	}
	panel_redraw(&pad);
}

static void
shake_on(void *data)
{
	(void)data;
	shake_timer = 0;
	if (ui_now() - shaking >= SHAKE) {
		shaking = 0;
		clear_typed();
		panel_redraw(&pad); // the keys, too
	} else {
		shake_timer = ui_timer(0.016, shake_on, NULL);
		panel_redraw_region(&pad, "dots");
	}
}

static void
shake(void)
{
	shaking = ui_now();
	ui_timer_stop(&shake_timer);
	shake_timer = ui_timer(settings.motion ? 0.016 : SHAKE, shake_on, NULL);
}

/*
 * The pad comes and goes.
 */

static void press(const char *region);

static void
key(xkb_keysym_t sym, bool shift, bool ctrl)
{
	(void)shift;
	char region[] = "key:0";
	if (!pad.on || !ui_connected() || ctrl) {
		return; // nobody sees how many there are
	}
	if (sym >= XKB_KEY_0 && sym <= XKB_KEY_9) {
		region[4] = (char)('0' + (sym - XKB_KEY_0));
		press(region);
	} else if (sym == XKB_KEY_BackSpace || sym == XKB_KEY_Escape) {
		press(sym == XKB_KEY_BackSpace ? "key:back" : "key:cancel");
	}
}

static const struct own own = {.key = key};

static void
pad_open(enum use what, enum step at, const char *from)
{
	char hash[CRYPT_OUTPUT_SIZE];
	turn++;
	use = what;
	step = at;
	trouble = at == PRESENT && read_hash(pin_file, hash) == BROKEN ? DAMAGED : FINE;
	hinted = false;
	shaking = 0;
	ui_timer_stop(&shake_timer);
	ui_timer_stop(&drop_timer);
	forget();
	panel_add(&pad);
	panel_redraw(&pad);
	panel_show(&pad, from);
	typing_own(HOLD_PAD, &own);
	wait_tick(NULL);
}

static void
drop(void *data)
{
	(void)data;
	drop_timer = 0;
	panel_drop(&pad); // its picture takes room at psl-spaced
}

static void
pad_close(void)
{
	if (use == NOTHING) {
		return;
	}
	turn++;
	use = NOTHING;
	forget();
	ui_timer_stop(&idle_timer);
	ui_timer_stop(&wait_timer);
	ui_timer_stop(&shake_timer);
	shaking = 0;
	panel_hide(&pad);
	typing_own(HOLD_PAD, NULL);
	ui_timer_stop(&drop_timer);
	drop_timer = ui_timer(2, drop, NULL);
}

void
lock_look(void)
{
	bool has = lock_has_pin();
	if (has != had) {
		had = has;
		settings_send();
		shell_changed(CH_MODE);
	}
	if (has) {
		return;
	}
	tries = 0;
	wait_until = 0;
	if (shell_mode == MODE_SHUT) {
		mode_unlocked();
	} else if (use == CHANGE || use == TAKE_AWAY) {
		pad_close();
	}
}

static void
no_pin(void)
{
	toast(T("There is no PIN yet", "还没有设密码"));
}

void
lock_now(void)
{
	lock_look();
	if (had) {
		mode_ask(MODE_SHUT);
	} else {
		no_pin();
	}
}

void
lock_begin(void)
{
	if (lock_has_pin()) {
		pad_open(UNLOCK, PRESENT, NULL);
	}
	lock_look(); // without a PIN it opens at once
}

void
lock_end(void)
{
	pad_close();
}

static bool
has_keys(const char *path)
{
	char *text = read_file(path, 65536);
	bool any = false;
	for (char *save = NULL, *line = text ? strtok_r(text, "\r\n", &save) : NULL; line; line = strtok_r(NULL, "\r\n", &save)) {
		line += strspn(line, " \t");
		any = any || (line[0] && line[0] != '#');
	}
	free(text);
	return any;
}

// Whether a computer gets into this headset, for somebody who has forgotten the PIN: with a key for ssh, or because this is
// an image for development, where the cable leads to a shell of root (stages/stageA/rootfs).
static bool
way_in(void)
{
	const char *root = getenv("PSL_SHELL_SYSROOT"), *home = getenv("HOME");
	const struct passwd *who = getpwuid(getuid());
	char login[512], keys[512], own_keys[512];
	root = root ? root : "";
	snprintf(login, sizeof(login), "%s/etc/systemd/system/serial-getty@.service.d/10-psl-autologin.conf", root);
	snprintf(keys, sizeof(keys), "%s/etc/ssh/authorized_keys.d/%s", root, who ? who->pw_name : "");
	snprintf(own_keys, sizeof(own_keys), "%s/.ssh/authorized_keys", home ? home : "");
	return access(login, F_OK) == 0 || has_keys(keys) || has_keys(own_keys);
}

void
lock_set(const char *from)
{
	lock_look();
	if (from) {
		shell_close(from); // it would stick out behind the pad
	}
	pad_open(had ? CHANGE : SET, had ? PRESENT : way_in() ? NEW : NO_WAY_IN, from);
}

void
lock_remove(const char *from)
{
	lock_look();
	if (had) {
		pad_open(TAKE_AWAY, PRESENT, from);
	} else {
		no_pin();
	}
}

/*
 * What is typed.
 */

static const char *
not_done(bool saving)
{
	return saving ? T("The PIN was not saved", "密码没有存好") : T("The PIN was not removed", "密码没有去掉");
}

// mine, here and below: the pad is still there for the same thing as when the job began.
static void
could_not_write(bool mine)
{
	const bool saving = job.what == SAVE;
	fprintf(stderr, "psl-shell: the PIN was not %s: %s\n", saving ? "saved" : "removed", strerror(job.error));
	if (mine) {
		trouble = FAILED;
		reason = job.error;
		step = saving ? NEW : PRESENT;
		forget();
	} else {
		toast_icon("warning", not_done(saving));
	}
}

static void
saved(bool mine)
{
	tries = 0;
	wait_until = 0;
	if (mine) {
		pad_close();
	}
	lock_look();
	toast_icon("lock", mode_worn_known() ? T("The PIN is set", "密码设好了")
	                                     : T("The PIN is set. “Lock” and every start ask for it",
	                                         "密码设好了。开机和点“锁定”的时候会锁"));
}

static void
wrong(bool mine)
{
	wait_begin(job.counted);
	if (mine) {
		trouble = NOT_RIGHT;
		hinted = true;
		shake();
	}
	if (use != NOTHING && to_wait() > 0) {
		wait_tick(NULL);
	}
}

static void
right(bool mine)
{
	if (job.what == REMOVE) {
		lock_look();
		toast(T("The PIN is removed", "密码去掉了"));
	} else if (mine && use == UNLOCK) {
		mode_unlocked();
	} else if (mine) {
		step = NEW;
		forget();
	}
}

static void
done(void *data)
{
	(void)data;
	const bool mine = job.turn == turn;
	busy = false;
	tries = job.tries;
	if (job.verdict != WRONG) {
		clear_typed(); // wrong ones shake first. Whatever else it was: the pad may stay, and then counts from the beginning
	}
	if (job.error) {
		could_not_write(mine);
	} else if (job.what == SAVE) {
		saved(mine);
	} else if (job.verdict == RIGHT) {
		right(mine);
	} else if (job.verdict == WRONG) {
		wrong(mine);
	} else if (job.verdict == GONE) {
		lock_look();
	} else if (mine) {
		trouble = DAMAGED;
	}
	if (use != NOTHING) {
		idle_again();
		panel_redraw(&pad);
	}
}

static void
begin(enum task what)
{
	job = (struct job){.what = what, .turn = turn, .tries = tries};
	memcpy(job.digits, typed, sizeof(job.digits));
	forget();
	ndigits = DIGITS; // they stay to be seen until there is an answer
	busy = true;
	in_background(work, done, NULL);
}

static void
all_typed(void)
{
	if (step == PRESENT) {
		begin(use == TAKE_AWAY ? REMOVE : CHECK);
	} else if (step == NEW) {
		memcpy(first, typed, sizeof(first));
		clear_typed();
		step = AGAIN;
	} else if (!strcmp(first, typed)) {
		begin(SAVE);
	} else {
		explicit_bzero(first, sizeof(first));
		step = NEW;
		trouble = DIFFERENT;
		shake();
	}
}

static void
digit(char c)
{
	lock_look(); // another program may have taken the PIN away
	if (use == NOTHING || !digits_count()) {
		return;
	}
	trouble = FINE;
	typed[ndigits++] = c;
	idle_again();
	if (ndigits == DIGITS) {
		all_typed();
	}
	panel_redraw(&pad);
}

// It may be a key of the picture before this one: psl-spaced has locked the headset while a new PIN was typed, and the pad has
// become another one just now.
static void
press(const char *region)
{
	if (use == NOTHING) {
		return; // it is on its way out
	}
	if (!strcmp(region, "go") && step == NO_WAY_IN) {
		step = NEW;
		panel_redraw(&pad);
	} else if (!strcmp(region, "key:cancel") && use != UNLOCK) {
		pad_close();
	} else if (!strcmp(region, "key:back") && digits_count() && ndigits) {
		typed[--ndigits] = 0;
		idle_again();
		panel_redraw(&pad);
	} else if (!strncmp(region, "key:", 4) && region[4] >= '0' && region[4] <= '9') {
		digit(region[4]);
	}
}

static void
click(struct panel *p, const char *region, double x, double y)
{
	(void)p;
	(void)x;
	(void)y;
	press(region);
}

static void
shown(struct panel *p, bool on, const char *why)
{
	(void)why;
	if (on || panel_wanted(p) || use == NOTHING) {
		return;
	}
	if (use == UNLOCK) {
		panel_show(p, NULL); // there is no other way in
	} else {
		pad_close();
	}
}

/*
 * How it looks.
 */

#define W 420.0
#define H 508.0
#define PAD 32.0
#define INNER (W - 2 * PAD)
#define KEY_W 108.0
#define KEY_H 64.0
#define GAP 16.0
#define TOP 172.0 // of the keys
#define DOT 16.0
#define DOT_GAP 24.0

static const char *
failed_because(int error)
{
	switch (error) {
	case ENOSPC:
	case EDQUOT: return T("The disk is full", "磁盘满了");
	case EACCES:
	case EPERM:
	case EROFS: return T("The folder of the settings cannot be written to", "放设置的文件夹不能写");
	default: return T("Something went wrong when it was written", "写文件的时候出错了");
	}
}

static const char *
title(char *buf, size_t size)
{
	double left = ceil(to_wait());
	if (left > 0 && !shaking) {
		bool minutes = left > 60;
		int n = (int)(minutes ? ceil(left / 60) : left);
		snprintf(buf, size, minutes ? T("Wait %d minutes", "请等 %d 分钟") : n == 1 ? T("Wait %d second", "请等 %d 秒") : T("Wait %d seconds", "请等 %d 秒"), n);
		return buf;
	}
	switch (trouble) {
	case NOT_RIGHT: return T("Wrong PIN", "密码不对");
	case DAMAGED: return T("The PIN file is damaged", "密码文件坏了");
	case DIFFERENT: return T("Not the same, start again", "两次不一样，重新输");
	case FAILED: return not_done(use != TAKE_AWAY);
	case FINE: break;
	}
	return step == NEW      ? T("Enter a new PIN", "输入新密码")
	       : step == AGAIN  ? T("Enter it again", "再输一次")
	       : use == UNLOCK  ? T("Enter the PIN", "输入锁屏密码")
	                        : T("Enter the current PIN", "输入现在的密码");
}

static const char *
below_title(void)
{
	if (trouble == FAILED) {
		return failed_because(reason);
	}
	if (trouble == DAMAGED) {
		return T("From a computer, remove it with\npsl-desktopctl passcode remove", "用电脑连进来去掉它，运行\npsl-desktopctl passcode remove");
	}
	if (to_wait() > 0) {
		return T("Forgotten? From a computer, remove it with\npsl-desktopctl passcode remove",
		         "忘了密码：用电脑连进来去掉它，运行\npsl-desktopctl passcode remove");
	}
	return hinted && use == UNLOCK
	           ? T("Press the crown to press the key that is lit. Press the function key four times to point with the head.",
	               "按一下旋钮，就按下亮着的键\n按四下功能键，换成用头指")
	           : "";
}

static void
draw_dots(struct panel *p, cairo_t *cr)
{
	double t = shaking && settings.motion ? (ui_now() - shaking) / SHAKE : 1;
	double off = t < 1 ? 12 * sin(t * 6 * M_PI) * (1 - t) : 0;
	double x = (W - DIGITS * DOT - (DIGITS - 1) * DOT_GAP) / 2 + off, y = 132 - DOT / 2;
	ui_region(p, "dots", UI_AREA, PAD, y - 4, INNER, DOT + 8);
	for (int i = 0; i < DIGITS; i++, x += DOT + DOT_GAP) {
		if (i < ndigits) {
			ui_box(cr, x, y, DOT, DOT, DOT / 2, UI_TEXT, 1);
		} else {
			ui_round(cr, x + 1, y + 1, DOT - 2, DOT - 2, DOT / 2 - 1);
			ui_color(cr, UI_TEXT2, 1);
			cairo_set_line_width(cr, 2);
			cairo_stroke(cr);
		}
	}
}

// text: a digit or a word; NULL: the icon
static void
draw_key(struct panel *p, cairo_t *cr, const char *region, int column, int line, const char *text, bool works)
{
	double x = PAD + column * (KEY_W + GAP), y = TOP + line * (KEY_H + GAP), cx = x + KEY_W / 2, cy = y + KEY_H / 2;
	bool down = works && ui_down(p, region), hot = works && (down || ui_hot(p, region));
	bool number = text && !text[1];
	double alpha = works ? 1 : 0.45;
	ui_region(p, region, UI_BUTTON, x, y, KEY_W, KEY_H);
	cairo_save(cr);
	if (down) {
		cairo_translate(cr, cx, cy);
		cairo_scale(cr, 0.95, 0.95);
		cairo_translate(cr, -cx, -cy);
	}
	ui_box(cr, x, y, KEY_W, KEY_H, KEY_H / 2, hot ? UI_TILE_HOT : UI_TILE, hot || (works && number) ? 1 : 0.6);
	if (text) {
		ui_text_mid(cr, text, x + 8, cy, KEY_W - 16, (struct ui_text){.size = number ? 32 : 17, .alpha = alpha, .align = UI_CENTER});
	} else {
		ui_icon(cr, "backspace", cx, cy, 28, UI_TEXT, alpha);
	}
	if (hot) {
		ui_ring(cr, x, y, KEY_W, KEY_H, KEY_H / 2);
	}
	cairo_restore(cr);
}

static void
draw_no_way_in(struct panel *p, cairo_t *cr)
{
	const struct ui_text big = {.size = 24, .weight = 700, .align = UI_CENTER, .lines = 3},
	                     small = {.size = 16, .weight = 400, .rgb = UI_TEXT2, .align = UI_CENTER, .lines = 4};
	double y = 164;
	ui_icon(cr, "warning", W / 2, 104, 56, UI_WARN, 1);
	y += ui_text(cr, T("No computer can connect to this headset", "没有电脑能连进这台头显"), PAD, y, INNER, big) + 12;
	ui_text(cr, T("If the PIN is forgotten, the system has to be installed again.", "忘了密码只能重新装系统。"), PAD, y, INNER, small);
	ui_text_button(p, cr, "go", T("Set it anyway", "还是要设"), PAD, H - PAD - 2 * 56 - 12, INNER, 56, 0);
	ui_text_button(p, cr, "key:cancel", T("Cancel", "取消"), PAD, H - PAD - 56, INNER, 56, UI_ON);
}

static void
draw(struct panel *p, cairo_t *cr)
{
	char buf[64];
	bool works = digits_count();
	ui_region(p, "plate", UI_AREA, 0, 0, W, H);
	ui_plate(cr, 0, 0, W, H, 40);
	if (step == NO_WAY_IN) {
		draw_no_way_in(p, cr);
		return;
	}
	ui_text_mid(cr, title(buf, sizeof(buf)), PAD, 44, INNER, (struct ui_text){.size = 24, .weight = 700, .align = UI_CENTER});
	ui_text(cr, below_title(), PAD, 64, INNER, (struct ui_text){.size = 14, .weight = 400, .rgb = UI_TEXT2, .align = UI_CENTER, .lines = 2});
	draw_dots(p, cr);
	for (int i = 1; i <= 9; i++) {
		const char text[] = {(char)('0' + i), 0}, region[] = {'k', 'e', 'y', ':', text[0], 0};
		draw_key(p, cr, region, (i - 1) % 3, (i - 1) / 3, text, works);
	}
	if (use != UNLOCK) {
		draw_key(p, cr, "key:cancel", 0, 3, T("Cancel", "取消"), true);
	}
	draw_key(p, cr, "key:0", 1, 3, "0", works);
	draw_key(p, cr, "key:back", 2, 3, NULL, works && ndigits);
}

static struct panel pad = {.id = "pin", .kind = "pin", .w = W, .h = H, .draw = draw, .click = click, .hold = click, .shown = shown};

/*
 * The part.
 */

static void
start(void)
{
	had = lock_has_pin();
	tries = had ? read_tries() : 0;
	wait_begin(true); // from the beginning again: nobody knows how long the device was off
}

// While it is locked the crown presses the key that is lit, for hands that cannot be seen.
static bool
action(const char *name, const char *by)
{
	(void)by;
	if (shell_mode != MODE_SHUT || !list_has("choose,next,previous", name)) {
		return false;
	}
	if (!power_crown(name) && !strcmp(name, "choose") && pad.on) {
		press(pad.hot);
	}
	return true;
}

// lock. pin set, pin remove: open the pad. pin removed: somebody has taken the file away.
static bool
command(int argc, char **argv)
{
	if (argc == 1 && !strcmp(argv[0], "lock")) {
		lock_now();
		return true;
	}
	if (argc < 1 || strcmp(argv[0], "pin") != 0) {
		return false;
	}
	const char *what = argc == 2 ? argv[1] : "";
	if (!strcmp(what, "set")) {
		lock_set(NULL);
	} else if (!strcmp(what, "remove")) {
		lock_remove(NULL);
	} else if (!strcmp(what, "removed")) {
		lock_look();
	} else {
		fprintf(stderr, "psl-shell: pin set, pin remove, or pin removed. A PIN is only typed on the pad\n"); // not what it was
	}
	return true;
}

static void
shot(const char *dir, const char *suffix, const char *hot, enum use what, enum step at, enum trouble wrong, int n)
{
	use = what;
	step = at;
	trouble = wrong;
	ndigits = n;
	ui_shot(&pad, dir, suffix, hot, NULL);
}

static void
shots(const char *dir)
{
	shot(dir, "", NULL, UNLOCK, PRESENT, FINE, 0);
	shot(dir, "-hot", "key:5", UNLOCK, PRESENT, FINE, 2);
	hinted = true;
	shot(dir, "-hint", NULL, UNLOCK, PRESENT, FINE, 0);
	shot(dir, "-wrong", NULL, UNLOCK, PRESENT, NOT_RIGHT, 0);
	busy = true;
	shot(dir, "-checking", "key:0", UNLOCK, PRESENT, FINE, 4);
	busy = false;
	wait_until = boot_now() + 29.5;
	shot(dir, "-wait", NULL, UNLOCK, PRESENT, NOT_RIGHT, 0);
	wait_until = boot_now() + 14.5 * 60;
	shot(dir, "-wait-long", NULL, CHANGE, PRESENT, NOT_RIGHT, 0);
	wait_until = 0;
	shot(dir, "-damaged", NULL, UNLOCK, PRESENT, DAMAGED, 0);
	shot(dir, "-present", "key:cancel", CHANGE, PRESENT, FINE, 0);
	shot(dir, "-new", NULL, SET, NEW, FINE, 0);
	shot(dir, "-again", NULL, SET, AGAIN, FINE, 1);
	shot(dir, "-different", NULL, SET, NEW, DIFFERENT, 0);
	reason = ENOSPC;
	shot(dir, "-failed", NULL, SET, NEW, FAILED, 0);
	reason = EROFS;
	shot(dir, "-not-removed", NULL, TAKE_AWAY, PRESENT, FAILED, 0);
	shot(dir, "-no-way-in", NULL, SET, NO_WAY_IN, FINE, 0);
	shot(dir, "-no-way-in-hot", "go", SET, NO_WAY_IN, FINE, 0);
	use = NOTHING;
}

const struct part part_lock = {.name = "lock", .start = start, .action = action, .command = command, .shots = shots};
