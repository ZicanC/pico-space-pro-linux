// SPDX-License-Identifier: BSL-1.0
/*
 * status.c - what the shell knows about the machine: time, battery, network, volume, brightness, keyboard, whether it can
 * draw sceneries (struct status), and the line that shows some of it on the library and on the dock. 05-shell.md 9.
 *
 * Everything is read again at every full and half minute, and when the kernel says that a link, a route or an input
 * device has come or gone. PSL_SHELL_SYSROOT is put in front of /sys, /proc and /dev (for tests).
 */
#define _GNU_SOURCE
#include "shell.h"

#include "../shell-proto/shell_proto.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <glib.h>
#include <linux/if.h>
#include <linux/netlink.h>
#include <linux/rfkill.h>
#include <linux/route.h>
#include <linux/rtnetlink.h>
#include <linux/wireless.h>
#include <math.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/inotify.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/timerfd.h>
#include <sys/wait.h>
#include <unistd.h>

#define PATH_LEN 640
#define BATTERY_LOW 15 // percent; drawn red from here on
#define UI_DANGER_TEXT 0xFF8A7E // UI_DANGER is too dark for letters and signs on the grounds of the panels

struct status status;
static char root[256];
static int soon; // timer: something has changed, look at everything in a moment

/*
 * Files of the kernel.
 */

// The first line of dir/name. false: there is no such file, or it is empty.
static bool
line(const char *dir, const char *name, char *out, size_t size)
{
	char path[PATH_LEN];
	out[0] = 0;
	if (snprintf(path, sizeof(path), "%s/%s", dir, name) >= (int)sizeof(path)) {
		return false;
	}
	char *text = read_file(path, 255);
	if (!text) {
		return false;
	}
	text[strcspn(text, "\n")] = 0;
	copy_str(out, size, text);
	free(text);
	return out[0] != 0;
}

static bool
line_is(const char *dir, const char *name, const char *value)
{
	char text[64];
	return line(dir, name, text, sizeof(text)) && !strcmp(text, value);
}

static bool
number(const char *dir, const char *name, long *out)
{
	char text[64], *end;
	if (!line(dir, name, text, sizeof(text))) {
		return false;
	}
	*out = strtol(text, &end, 0);
	return end != text;
}

// Goes through the entries of a directory below the root: dir gets the path of the next one. false: that was all.
struct walk
{
	DIR *d;
	char top[PATH_LEN - 256];
	const char *name;
	char dir[PATH_LEN - 32];
};

static void
walk_begin(struct walk *w, const char *top)
{
	snprintf(w->top, sizeof(w->top), "%s%s", root, top);
	w->d = opendir(w->top);
}

static bool
walk_next(struct walk *w)
{
	struct dirent *e = NULL;
	do {
		e = w->d ? readdir(w->d) : NULL;
	} while (e && (e->d_name[0] == '.' ||
	               snprintf(w->dir, sizeof(w->dir), "%s/%s", w->top, e->d_name) >= (int)sizeof(w->dir)));
	if (!e) {
		if (w->d) {
			closedir(w->d);
		}
		return false;
	}
	w->name = e->d_name;
	return true;
}

// A table of /proc, to be freed.
static char *
table(const char *name)
{
	char path[PATH_LEN];
	snprintf(path, sizeof(path), "%s/proc/net/%s", root, name);
	return read_file(path, 65536);
}

/*
 * Time and battery.
 */

static void
read_time(struct status *s)
{
	time_t t = time(NULL);
	tzset(); // the time zone may have been changed
	localtime_r(&t, &s->now);
	s->now.tm_sec = 0;
}

static void
read_battery(struct status *s)
{
	struct walk w;
	long percent, sum = 0;
	int n = 0;
	for (walk_begin(&w, "/sys/class/power_supply"); walk_next(&w);) {
		// Scope "Device" is the battery of something that is connected, a mouse for example.
		if (!line_is(w.dir, "type", "Battery") || line_is(w.dir, "scope", "Device") || !number(w.dir, "capacity", &percent)) {
			continue;
		}
		sum += percent < 0 ? 0 : percent > 100 ? 100 : percent;
		n++;
		s->charging = s->charging || line_is(w.dir, "status", "Charging") || line_is(w.dir, "status", "Full");
	}
	s->has_battery = n > 0;
	s->battery = n ? (int)(sum / n) : 0;
}

/*
 * Network.
 */

// There is a way out: a default route that is up and does not refuse everything.
static bool
default_route(void)
{
	bool found = false;
	char dev[32], dest6[40];
	unsigned dest, mask, plen, flags;
	char *text = table("route");
	for (char *save, *l = text ? strtok_r(text, "\n", &save) : NULL; l; l = strtok_r(NULL, "\n", &save)) {
		found = found || (sscanf(l, "%31s %x %*x %x %*d %*d %*d %x", dev, &dest, &flags, &mask) == 4 && !dest && !mask &&
		                  (flags & RTF_UP) && !(flags & RTF_REJECT) && strcmp(dev, "lo") != 0);
	}
	free(text);
	text = table("ipv6_route");
	for (char *save, *l = text ? strtok_r(text, "\n", &save) : NULL; l; l = strtok_r(NULL, "\n", &save)) {
		found = found || (sscanf(l, "%39s %x %*s %*x %*s %*x %*x %*x %x %31s", dest6, &plen, &flags, dev) == 4 &&
		                  !strtoul(dest6, NULL, 16) && !plen && (flags & RTF_UP) && !(flags & RTF_REJECT) && strcmp(dev, "lo") != 0);
	}
	free(text);
	return found;
}

// The strength of the connection, 1 ... 3.
static int
signal_bars(const char *dev)
{
	char name[32];
	double link, level;
	int bars = 3; // connected, and nobody says how well
	char *text = table("wireless");
	for (char *save, *l = text ? strtok_r(text, "\n", &save) : NULL; l; l = strtok_r(NULL, "\n", &save)) {
		if (sscanf(l, " %31[^: ]: %*x %lf %lf", name, &link, &level) != 3 || strcmp(name, dev) != 0) {
			continue;
		}
		if (level < 0) { // dBm
			bars = level >= -60 ? 3 : level >= -72 ? 2 : 1;
		} else { // of 70
			bars = link >= 50 ? 3 : link >= 30 ? 2 : 1;
		}
	}
	free(text);
	return bars;
}

// The wireless extension is enough for this and needs no library; without it the network has no name here.
static void
network_name(const char *dev, char *out, size_t size)
{
	char name[IW_ESSID_MAX_SIZE + 2] = "";
	struct iwreq rq = {.u.essid = {.pointer = name, .length = IW_ESSID_MAX_SIZE + 1}};
	copy_str(rq.ifr_name, sizeof(rq.ifr_name), dev);
	int s = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
	if (s < 0) {
		return;
	}
	if (ioctl(s, SIOCGIWESSID, &rq) == 0 && g_utf8_validate(name, -1, NULL)) {
		copy_str(out, size, name);
	}
	close(s);
}

static void
read_wifi(struct status *s)
{
	struct walk w;
	char dev[32] = "";
	bool connected = false, is_up = false, has_switch = false, is_on = false;
	for (walk_begin(&w, "/sys/class/net"); walk_next(&w);) {
		char path[PATH_LEN];
		long flags = 0;
		snprintf(path, sizeof(path), "%s/wireless", w.dir);
		if (access(path, F_OK) != 0) {
			continue;
		}
		s->has_wifi = true;
		is_up = is_up || (number(w.dir, "flags", &flags) && (flags & IFF_UP));
		if (!connected && line_is(w.dir, "operstate", "up")) {
			connected = true;
			copy_str(dev, sizeof(dev), w.name);
		}
	}
	if (!s->has_wifi) {
		return;
	}
	char path[PATH_LEN];
	snprintf(path, sizeof(path), "%s/dev/rfkill", root);
	s->wifi_fixed = access(path, W_OK) != 0;
	for (walk_begin(&w, "/sys/class/rfkill"); walk_next(&w);) {
		if (line_is(w.dir, "type", "wlan")) {
			has_switch = true;
			is_on = is_on || !(line_is(w.dir, "soft", "1") || line_is(w.dir, "hard", "1"));
		}
	}
	s->wifi_on = has_switch ? is_on : is_up;
	if (s->wifi_on && connected) {
		s->wifi_bars = signal_bars(dev);
		network_name(dev, s->wifi_name, sizeof(s->wifi_name));
	}
}

void
status_set_wifi(bool on)
{
	char path[PATH_LEN];
	struct rfkill_event ev = {.type = RFKILL_TYPE_WLAN, .op = RFKILL_OP_CHANGE_ALL, .soft = !on};
	snprintf(path, sizeof(path), "%s/dev/rfkill", root);
	int fd = open(path, O_WRONLY | O_CLOEXEC | O_NONBLOCK);
	bool ok = fd >= 0 && write(fd, &ev, sizeof(ev)) == (ssize_t)sizeof(ev);
	if (fd >= 0) {
		close(fd);
	}
	if (!ok) {
		toast(T("This system does not let you switch Wi-Fi here", "系统不允许在这里开关 WLAN"));
		return;
	}
	status.wifi_on = on;
	if (!on) {
		status.wifi_bars = 0;
		memset(status.wifi_name, 0, sizeof(status.wifi_name));
	}
	shell_changed(CH_STATUS);
}

/*
 * Brightness.
 */

static char light_dir[PATH_LEN - 32];
static long light_max;

static void
read_light(struct status *s)
{
	struct walk w;
	long value, max;
	for (walk_begin(&w, "/sys/class/backlight"); walk_next(&w);) {
		char path[PATH_LEN];
		snprintf(path, sizeof(path), "%s/brightness", w.dir);
		if (s->has_light || access(path, W_OK) != 0 || !number(w.dir, "brightness", &value) ||
		    !number(w.dir, "max_brightness", &max) || max <= 0) {
			continue;
		}
		s->has_light = true;
		s->light = fmin(fmax((double)value / (double)max, 0), 1);
		copy_str(light_dir, sizeof(light_dir), w.dir);
		light_max = max;
	}
}

void
status_set_light(double v)
{
	if (!status.has_light) {
		return;
	}
	char path[PATH_LEN];
	long value = lround(fmin(fmax(v, 0), 1) * (double)light_max);
	value = value < 1 ? 1 : value; // 0 can turn the panel off
	snprintf(path, sizeof(path), "%s/brightness", light_dir);
	int fd = open(path, O_WRONLY | O_TRUNC | O_CLOEXEC);
	if (fd < 0) {
		return;
	}
	if (dprintf(fd, "%ld\n", value) > 0) {
		status.light = (double)value / (double)light_max;
		shell_changed(CH_STATUS);
	}
	close(fd);
}

/*
 * Keyboard.
 */

// A real one: with letters on it, and connected by USB or Bluetooth. The keys of the headset are a keyboard for the kernel
// as well, and so is what a program makes to press keys with.
static bool
read_keyboard(void)
{
	char keys[256];
	bool found = false;
	struct walk w;
	for (walk_begin(&w, "/sys/class/input"); walk_next(&w);) {
		if (strncmp(w.name, "event", 5) != 0 || !line(w.dir, "device/capabilities/key", keys, sizeof(keys)) ||
		    (!line_is(w.dir, "device/id/bustype", "0003") && !line_is(w.dir, "device/id/bustype", "0005"))) {
			continue;
		}
		const char *last = strrchr(keys, ' '); // the keys with the lowest numbers: escape, digits, Q to D
		found = found || (~strtoull(last ? last + 1 : keys, NULL, 16) & 0xfffffffe) == 0;
	}
	return found;
}

/*
 * Volume: the tool of the sound system is asked when one is installed.
 */

static const struct
{
	const char *get, *set; // for sh; $1 is the volume in percent
} mixers[] = {
    {"wpctl get-volume @DEFAULT_AUDIO_SINK@ 2>/dev/null",
     "wpctl set-volume @DEFAULT_AUDIO_SINK@ $1% && wpctl set-mute @DEFAULT_AUDIO_SINK@ 0"},
    {"amixer -M sget Master 2>/dev/null", "amixer -q -M sset Master $1% unmute"},
};
#define NMIXERS (sizeof(mixers) / sizeof(mixers[0]))
static size_t mixer;            // the one in use; NMIXERS: none is installed
static bool mixer_busy;         // a program of it runs
static double volume_next = -1; // is to be set as soon as that has ended

// "Volume: 0.40 [MUTED]" (wpctl), "Front Left: Playback 40000 [61%] [on]" (amixer)
static bool
volume_parse(const char *out, double *v, bool *muted)
{
	const char *p = strchr(out, '[');
	if (sscanf(out, "Volume: %lf", v) == 1) {
		*muted = strstr(out, "[MUTED]") != NULL;
	} else if (p && sscanf(p, "[%lf%%]", v) == 1) {
		*v /= 100;
		*muted = strstr(out, "[off]") != NULL;
	} else {
		return false;
	}
	*v = isfinite(*v) ? fmin(fmax(*v, 0), 1) : 0;
	return true;
}

static void volume_sent(int st, const char *out, void *data);

static void
volume_send(void)
{
	char percent[8];
	snprintf(percent, sizeof(percent), "%.0f", volume_next * 100);
	const char *argv[] = {"sh", "-c", mixers[mixer].set, "sh", percent, NULL};
	volume_next = -1;
	mixer_busy = ui_spawn(argv, volume_sent, NULL);
}

static void
volume_sent(int st, const char *out, void *data)
{
	(void)st;
	(void)out;
	(void)data;
	mixer_busy = false;
	if (volume_next >= 0) {
		volume_send();
	}
}

static void volume_ask(void);

static void
volume_got(int st, const char *out, void *data)
{
	(void)data;
	mixer_busy = false;
	if (volume_next >= 0) {
		volume_send(); // what has been read is old
		return;
	}
	if (WIFEXITED(st) && WEXITSTATUS(st) == 127) { // not installed
		mixer++;
		volume_ask();
		return;
	}
	double v = 0;
	bool muted = false, has = st == 0 && volume_parse(out, &v, &muted);
	if (has != status.has_volume || fabs(v - status.volume) > 0.004 || muted != status.muted) {
		status.has_volume = has;
		status.volume = v;
		status.muted = muted;
		shell_changed(CH_STATUS);
	}
}

static void
volume_ask(void)
{
	if (!mixer_busy && mixer < NMIXERS) {
		const char *argv[] = {"sh", "-c", mixers[mixer].get, NULL};
		mixer_busy = ui_spawn(argv, volume_got, NULL);
	}
}

void
status_set_volume(double v)
{
	if (!status.has_volume) {
		return;
	}
	status.volume = volume_next = fmin(fmax(v, 0), 1);
	status.muted = false;
	shell_changed(CH_STATUS);
	if (!mixer_busy) {
		volume_send();
	}
}

/*
 * Sceneries (6.6). It is psl-spaced that draws them, or cannot.
 */

void
status_surroundings(const char *can, bool preparing)
{
	if (strcmp(status.surroundings, can) != 0 || status.preparing != preparing) {
		copy_str(status.surroundings, sizeof(status.surroundings), can);
		status.preparing = preparing;
		shell_changed(CH_STATUS);
	}
}

const char *
status_no_scenery(void)
{
	if (!strcmp(status.surroundings, "cpu")) {
		return T("Without a graphics processor a scenery would be too slow", "没有显卡，画环境太慢");
	}
	return strcmp(status.surroundings, "no") != 0 ? NULL : T("This headset cannot show a scenery", "这副头显画不了环境");
}

const char *
status_scenery(const char *name)
{
	return status.preparing ? T("Preparing", "正在准备") : name;
}

static void
message(const struct sm_msg *m)
{
	if (!strcmp(m->verb, "hello")) {
		status_surroundings(sm_get_or(m, "surroundings", ""), false);
	} else if (!strcmp(m->verb, "surroundings")) {
		status_surroundings(status.surroundings, !sm_int_or(m, "ready", 1));
	}
}

/*
 * Looking at everything.
 */

static void
look(void)
{
	struct status s;
	memset(&s, 0, sizeof(s)); // it is compared byte by byte
	read_time(&s);
	read_battery(&s);
	read_wifi(&s);
	read_light(&s);
	s.has_keyboard = read_keyboard();
	s.has_network = default_route();
	s.has_volume = status.has_volume;
	s.muted = status.muted;
	s.volume = status.volume;
	memcpy(s.surroundings, status.surroundings, sizeof(s.surroundings));
	s.preparing = status.preparing;
	if (memcmp(&s, &status, sizeof(s)) != 0) {
		bool keyboard = s.has_keyboard != status.has_keyboard;
		memcpy(&status, &s, sizeof(s));
		shell_changed(CH_STATUS);
		if (keyboard) {
			settings_send();
		}
	}
}

// Fires at the next full or half minute of the real clock: also right after the machine has slept, and when the clock is
// set. A little late, because time() lags behind.
static void
wait_for_time(int fd)
{
	struct itimerspec at = {.it_value = {.tv_sec = time(NULL) / 30 * 30 + 30, .tv_nsec = 20000000}};
	timerfd_settime(fd, TFD_TIMER_ABSTIME | TFD_TIMER_CANCEL_ON_SET, &at, NULL);
}

static void
on_time(int fd, short revents, void *data)
{
	(void)revents;
	(void)data;
	uint64_t times;
	if (read(fd, &times, sizeof(times)) < 0 && errno == EAGAIN) {
		return;
	}
	wait_for_time(fd);
	look();
	volume_ask();
}

static void
on_soon(void *data)
{
	(void)data;
	soon = 0;
	look();
}

// Links, routes and input devices come and go in bursts of messages. What they say is read from /sys and /proc.
static void
on_news(int fd, short revents, void *data)
{
	(void)revents;
	(void)data;
	char buf[8192];
	while (read(fd, buf, sizeof(buf)) > 0) {
	}
	if (!soon) {
		soon = ui_timer(0.1, on_soon, NULL);
	}
}

static void
start(void)
{
	const char *r = getenv("PSL_SHELL_SYSROOT");
	copy_str(root, sizeof(root), r ? r : "");
	int clock = timerfd_create(CLOCK_REALTIME, TFD_CLOEXEC | TFD_NONBLOCK);
	wait_for_time(clock);
	ui_watch(clock, POLLIN, on_time, NULL);
	struct sockaddr_nl sa = {.nl_family = AF_NETLINK, .nl_groups = RTMGRP_LINK | RTMGRP_IPV4_ROUTE | RTMGRP_IPV6_ROUTE};
	int fd = socket(AF_NETLINK, SOCK_RAW | SOCK_CLOEXEC | SOCK_NONBLOCK, NETLINK_ROUTE);
	if (fd >= 0 && bind(fd, (struct sockaddr *)&sa, sizeof(sa)) == 0) {
		ui_watch(fd, POLLIN, on_news, NULL);
	} else if (fd >= 0) {
		close(fd);
	}
	char devices[PATH_LEN];
	snprintf(devices, sizeof(devices), "%s/dev/input", root);
	fd = inotify_init1(IN_CLOEXEC | IN_NONBLOCK);
	if (fd >= 0 && inotify_add_watch(fd, devices, IN_CREATE | IN_DELETE) >= 0) {
		ui_watch(fd, POLLIN, on_news, NULL);
	} else if (fd >= 0) {
		close(fd);
	}
	look();
	volume_ask();
}

static bool
action(const char *name, const char *by)
{
	(void)by;
	bool up = !strcmp(name, "volume_up");
	if (!up && strcmp(name, "volume_down") != 0) {
		return false;
	}
	// Steps of 5 %, from the nearest one.
	status_set_volume(round(status.volume * 20) / 20 + (up ? 0.05 : -0.05));
	feedback_volume();
	return true;
}

/*
 * A battery that gets low (9.7). It is said when it falls to one of these, or is not charged any more and is there already.
 */

#define SAY_AGAIN 600.0 // s: the same is not said twice within this time

static const struct
{
	int percent;
	uint32_t rgb; // of the sign
} lows[] = {{0, 0}, {20, UI_WARN}, {10, UI_DANGER_TEXT}};
#define LOWS (int)(sizeof(lows) / sizeof(lows[0]))

static void
say_low(void)
{
	static int before = -1; // which of them it was at the last look, -1: nobody has looked yet
	static int due;         // which is still to be said, 0: none
	static double said[LOWS];
	int level = status.has_battery ? 0 : -1;
	for (int i = 1; i < LOWS && status.has_battery && !status.charging; i++) {
		level = status.battery <= lows[i].percent ? i : level;
	}
	if (before >= 0 && level > before) {
		due = level;
	}
	before = level;
	due = due > level ? level : due;
	if (due <= 0 || shell_mode == MODE_SHUT || !mode_worn()) {
		return; // nothing to say, or nobody would see it: later
	}
	if (!said[due] || ui_now() - said[due] >= SAY_AGAIN) {
		char text[96];
		snprintf(text, sizeof(text), T("%d%% of the battery is left, charge it soon", "电量还有 %d%%，该充电了"), status.battery);
		toast_sign("battery-low", lows[due].rgb, text);
		said[due] = ui_now();
	}
	due = 0;
}

static void
changed(unsigned what)
{
	if ((what & (CH_STATUS | CH_MODE)) && !toast_instead) { // the settings application leaves it to the shell
		say_low();
	}
}

/*
 * The line on the library and on the dock. Its drawing is made for a pill 36 high and grows with the hit area. That on the
 * library has the date as well: it is 44 high and as wide as it has to be, with smaller words and signs in it.
 */

#define PILL_H 36.0
#define PILL_PAD 14.0
#define PILL_GAP 9.0
#define DAY_H 44.0
#define DAY_PAD 18.0
#define DAY_IN (13.0 / 15) // so large is everything in it, against the dock: the words are 13 like the names below the icons
#define CELL_W 25.0 // the battery without its tip
#define CELL_GAP 7.0 // from there to the number
#define WIFI_W 18.0

static void
draw_battery(cairo_t *cr, double x, double cy, bool low, uint32_t ground)
{
	double h = 12.5, y = cy - h / 2, in = 2.5, mid = x + CELL_W / 2;
	ui_round(cr, x + 0.75, y + 0.75, CELL_W - 1.5, h - 1.5, 3);
	ui_color(cr, UI_TEXT, 0.75);
	cairo_set_line_width(cr, 1.5);
	cairo_stroke(cr);
	ui_box(cr, x + CELL_W + 1, cy - 2.25, 2, 4.5, 1, UI_TEXT, 0.75);
	ui_box(cr, x + in, y + in, fmax((CELL_W - 2 * in) * status.battery / 100, 2), h - 2 * in, 1.5, low ? UI_DANGER : UI_TEXT, 1);
	if (status.charging) {
		static const double bolt[][2] = {{1.6, -8}, {-4.8, 1.3}, {-0.6, 1.3}, {-1.6, 8}, {4.8, -1.5}, {0.6, -1.5}};
		for (int i = 0; i < 6; i++) {
			cairo_line_to(cr, mid + bolt[i][0], cy + bolt[i][1]);
		}
		cairo_close_path(cr);
		cairo_set_line_join(cr, CAIRO_LINE_JOIN_ROUND);
		cairo_set_line_width(cr, 3.5);
		ui_color(cr, ground, 1);
		cairo_stroke_preserve(cr);
		ui_color(cr, UI_TEXT, 1);
		cairo_fill(cr);
	}
}

static const char *
wifi_icon(void)
{
	static const char *const bars[] = {"wifi", "wifi-1", "wifi-2", "wifi-3"};
	return status.wifi_on ? bars[status.wifi_bars & 3] : "wifi-off";
}

struct words // what the line says
{
	char clock[80], charge[16]; // the date is before the clock
	struct ui_text big, small;
	double clock_w, charge_w;
	double w; // of everything together, without the edges, in the size it has on the dock
	bool low;
};

static struct words
words(bool day)
{
	static const char *const days[] = {"Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"};
	static const char *const days_zh[] = {"日", "一", "二", "三", "四", "五", "六"};
	static const char *const months[] = {"Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"};
	const struct tm *t = &status.now;
	struct words s = {.low = status.battery <= BATTERY_LOW && !status.charging, .big = {.size = 15, .weight = 600}};
	char date[48] = "";
	if (day && ui_chinese()) {
		snprintf(date, sizeof(date), "%d月%d日 周%s  ", t->tm_mon + 1, t->tm_mday, days_zh[t->tm_wday % 7]);
	} else if (day) {
		snprintf(date, sizeof(date), "%s, %d %s  ", days[t->tm_wday % 7], t->tm_mday, months[t->tm_mon % 12]);
	}
	snprintf(s.clock, sizeof(s.clock), "%s%02d:%02d", date, t->tm_hour, t->tm_min);
	snprintf(s.charge, sizeof(s.charge), "%d", status.battery);
	s.small = (struct ui_text){.size = day ? 15 : 14, .weight = 600, .rgb = s.low ? UI_DANGER_TEXT : UI_TEXT};
	s.clock_w = ui_text_width(s.clock, s.big);
	s.charge_w = ui_text_width(s.charge, s.small);
	s.w = s.clock_w + (status.has_battery ? PILL_GAP + CELL_W + CELL_GAP + s.charge_w : 0) + (status.has_wifi ? PILL_GAP + WIFI_W : 0);
	return s;
}

// w x h is the pill before it is scaled.
static void
draw_words(struct panel *p, cairo_t *cr, const struct words *s, double cx, double cy, double w, double h, double scale, bool day)
{
	bool hot = ui_hot(p, "status") || ui_down(p, "status");
	uint32_t ground = hot ? UI_TILE_HOT : UI_TILE;
	scale *= ui_down(p, "status") ? 0.95 : 1;
	cairo_save(cr);
	cairo_translate(cr, cx, cy);
	cairo_scale(cr, scale, scale);
	ui_box(cr, -w / 2, -h / 2, w, h, h / 2, ground, 1);
	if (hot) {
		ui_ring(cr, -w / 2, -h / 2, w, h, h / 2);
	}
	if (day) {
		cairo_scale(cr, DAY_IN, DAY_IN);
	}
	double x = -s->w / 2;
	ui_text_mid(cr, s->clock, x, 0, s->clock_w + 2, s->big);
	x += s->clock_w + PILL_GAP;
	double wifi = x + (day || !status.has_battery ? 0 : CELL_W + CELL_GAP + s->charge_w + PILL_GAP); // behind the battery on the dock
	if (status.has_wifi) {
		ui_icon(cr, wifi_icon(), wifi + WIFI_W / 2, 0, WIFI_W, UI_TEXT, status.wifi_bars ? 1 : 0.5);
		x += day ? WIFI_W + PILL_GAP : 0;
	}
	if (status.has_battery) {
		draw_battery(cr, x, 0, s->low, ground);
		ui_text_mid(cr, s->charge, x + CELL_W + CELL_GAP, 0, s->charge_w + 2, s->small);
	}
	cairo_restore(cr);
}

static void
declare(struct panel *p, double cx, double cy, double hw, double hh)
{
	ui_region(p, "status", UI_BUTTON, cx - hw / 2, cy - hh / 2, hw, hh);
	ui_tip(p, "status", T("Control centre", "控制中心"));
}

void
status_capsule(struct panel *p, cairo_t *cr, double cx, double cy, double hw, double hh)
{
	struct words s = words(false);
	double w = s.w + 2 * PILL_PAD;
	declare(p, cx, cy, hw, hh);
	draw_words(p, cr, &s, cx, cy, w, PILL_H, fmin((hh - 12) / PILL_H, hw / w), false);
}

double
status_day_width(void)
{
	return ceil(words(true).w * DAY_IN) + 2 * DAY_PAD;
}

void
status_day(struct panel *p, cairo_t *cr, double cx, double cy, double hw)
{
	struct words s = words(true);
	declare(p, cx, cy, hw, DAY_H + 12);
	draw_words(p, cr, &s, cx, cy, status_day_width(), DAY_H, 1, true);
}

/*
 * Pictures.
 */

static void
shot_draw(struct panel *p, cairo_t *cr)
{
	status_capsule(p, cr, p->w / 2, p->h / 2, p->w, p->h);
}

static void
shot_draw_day(struct panel *p, cairo_t *cr)
{
	status_day(p, cr, p->w / 2, p->h / 2, p->w);
}

static void
shot_low(const char *dir, const char *suffix, int battery)
{
	status.battery = battery;
	say_low();
	ui_shot(panel_find("toast"), dir, suffix, NULL, NULL);
}

static void
shots(const char *dir)
{
	struct status before = status;
	struct panel dock = {.id = "status-dock", .kind = "dock", .w = 160, .h = 48, .draw = shot_draw};
	struct panel library = {.id = "status-library", .kind = "library", .w = 360, .h = 56, .draw = shot_draw_day};
	for (struct panel *p = &dock; p; p = p == &dock ? &library : NULL) {
		ui_shot(p, dir, "", NULL, NULL);
		ui_shot(p, dir, "-hot", "status", NULL);
		status.battery = 100;
		status.charging = true;
		status.wifi_bars = 1;
		ui_shot(p, dir, "-charging", NULL, NULL);
		status.battery = 9;
		status.charging = false;
		status.wifi_on = false;
		ui_shot(p, dir, "-low", NULL, NULL);
		status.has_battery = status.has_wifi = false;
		ui_shot(p, dir, "-bare", NULL, NULL);
		status = before;
	}
	say_low(); // the first look
	shot_low(dir, "-battery", 20);
	shot_low(dir, "-battery-red", 10);
	status = before;
}

const struct part part_status = {
    .name = "status", .start = start, .changed = changed, .action = action, .message = message, .shots = shots};
