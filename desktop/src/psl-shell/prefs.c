// SPDX-License-Identifier: BSL-1.0
/*
 * prefs.c - the settings application (psl-shell --settings), 05-shell.md 9.9: one long page of groups in an ordinary
 * window (toplevel.c), with a list of the groups on the left. It runs beside the shell of the session, which keeps the
 * settings: what is changed here is told to it (settings.c), and what it writes is read again. Drawn for 900 x 600.
 */
#define _GNU_SOURCE
#include "shell.h"

#include "../psl-spaced/environment.h"

#include <arpa/inet.h>
#include <ifaddrs.h>
#include <math.h>
#include <net/if.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/inotify.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define NAV_W 240.0   // the list of the groups
#define TITLE_Y 48.0  // the middle of both titles
#define TOP 96.0      // where the list begins, and a group that has been chosen
#define CUT 84.0      // what goes up fades from there to here
#define ITEM_X 24.0   // a line of the list
#define ITEM_W 192.0
#define ITEM_H 48.0
#define ITEM_GAP 4.0
#define PART_GAP 16.0 // between the parts of the list
#define END 24.0      // below the page
#define CARD_W 564.0  // of a card when there is room on both sides of it
#define SIDE 48.0     // so much there, and at least so much:
#define SIDE_MIN 16.0
#define STACKED 520.0 // cards that are not so wide have the controls below the words
#define PAD 16.0      // in a card, and between two of them
#define CARD_R 24.0
#define LINE 72.0     // of a card: a name
#define LINE_1 86.0   // with a line about it
#define LINE_2 104.0  // with two
#define LINE_3 122.0  // with three: only where the controls are below them
#define SMALL 14.0    // the size of such words
#define HEAD 32.0     // small words above a card, with what is between
#define HEAD_GAP 12.0 // above them there is so much more than between two cards
#define CONTROL_H 56.0
#define SWITCH 72.0   // how wide the controls are: a switch, a button, one of two, of three (and sliders), of four values
#define BUTTON 112.0
#define TWO 216.0
#define THREE 272.0
#define FOUR 296.0
#define MESSAGE 56.0
#define SHOWN_APPS 32 // more never fit into one window
#define CARDS 32
#define N(a) ((int)(sizeof(a) / sizeof((a)[0])))

static struct panel prefs;

static struct group
{
	int part; // of the list
	const char *id, *icon, *en, *zh;
	double y; // on the page, as it was drawn last
} groups[] = {
    {1, "network", "wifi", "Wi-Fi", "WLAN", 0},
    {2, "interaction", "pinch", "Interaction", "交互", 0},
    {2, "keyboard", "keyboard", "Keyboard", "键盘", 0},
    {3, "windows", "windows", "Windows, space", "窗口和空间", 0},
    {4, "general", "settings", "General", "通用", 0},
    {4, "notifications", "bell", "Notifications", "通知", 0},
    {4, "sound", "volume", "Sound", "声音", 0},
    {4, "apps", "grid", "Applications", "应用", 0},
    {4, "lock", "lock", "Lock", "锁屏", 0},
    {5, "storage", "disk", "Storage", "存储", 0},
    {5, "about", "info", "About", "关于本机", 0},
};
#define NGROUPS N(groups)

// The page stands so that this group begins so much above TOP. It stays there when something above it becomes higher or lower.
static struct
{
	int group;
	double above;
} place;
static double scroll, scroll0, page_h; // how far that is from the beginning of the page; when the drag began; its length
static double nav, nav0;               // how far the list of the groups is moved up; when the drag began
static double slider_x, slider_w;      // where the sliders are
static double card_h[CARDS];           // how high the cards were when they were drawn last
static char row_app[SHOWN_APPS][64];   // which application the switches with this number belong to
static int nrow_apps;

/*
 * Facts that are looked up when the window opens, and now and then.
 */

static struct
{
	char system[96], kernel[140], host[80], packages[256];
	char addresses[256];
	double root_used, root_size, home_used, home_size, logs; // bytes; size 0: not a disk of its own, logs 0: not known
} facts;

static void
os_name(char *out, size_t size)
{
	char *text = read_file("/etc/os-release", 8192), *p = text ? strstr(text, "PRETTY_NAME=") : NULL;
	copy_str(out, size, "Linux");
	if (p && (p == text || p[-1] == '\n')) {
		p += strlen("PRETTY_NAME=");
		p[strcspn(p, "\n")] = 0;
		size_t n = strlen(p);
		if (n >= 2 && p[0] == '"' && p[n - 1] == '"') {
			p[n - 1] = 0;
			p++;
		}
		copy_str(out, size, p);
	}
	free(text);
}

static void
disk(const char *path, double *used, double *size)
{
	struct statvfs s;
	*used = *size = 0;
	if (statvfs(path, &s) == 0) {
		*size = (double)s.f_blocks * (double)s.f_frsize;
		*used = *size - (double)s.f_bfree * (double)s.f_frsize;
	}
}

static void
addresses(char *out, size_t size)
{
	struct ifaddrs *list = NULL;
	out[0] = 0;
	if (getifaddrs(&list) != 0) {
		return;
	}
	for (struct ifaddrs *i = list; i; i = i->ifa_next) {
		char ip[INET_ADDRSTRLEN], item[80];
		if (!i->ifa_addr || i->ifa_addr->sa_family != AF_INET || (i->ifa_flags & IFF_LOOPBACK) || !(i->ifa_flags & IFF_UP) ||
		    !inet_ntop(AF_INET, &((struct sockaddr_in *)(void *)i->ifa_addr)->sin_addr, ip, sizeof(ip))) {
			continue;
		}
		snprintf(item, sizeof(item), "%s%s", out[0] ? ", " : "", ip);
		size_t n = strlen(out);
		copy_str(out + n, size - n, item);
	}
	freeifaddrs(list);
}

static void
look_again(void)
{
	disk("/", &facts.root_used, &facts.root_size);
	disk("/home", &facts.home_used, &facts.home_size);
	struct stat a, b;
	if (stat("/", &a) != 0 || stat("/home", &b) != 0 || a.st_dev == b.st_dev) {
		facts.home_size = 0;
	}
	addresses(facts.addresses, sizeof(facts.addresses));
}

static void
packages_got(int st, const char *out, void *data)
{
	(void)data;
	(void)st; // it is not zero when one of them is not installed; the others are there all the same
	copy_str(facts.packages, sizeof(facts.packages), out);
	panel_redraw(&prefs);
}

static void
logs_got(int st, const char *out, void *data)
{
	(void)data;
	// "Archived and active journals take up 16.0M in the file system.": every unit is 1024 of the one before it
	static const char units[] = "BKMGT";
	const char *p = WIFEXITED(st) && WEXITSTATUS(st) == 0 ? strstr(out, "take up ") : NULL, *unit;
	double n;
	char letter;
	if (p && sscanf(p, "take up %lf%c", &n, &letter) == 2 && letter && (unit = strchr(units, letter))) {
		facts.logs = ldexp(n, 10 * (int)(unit - units));
		panel_redraw(&prefs);
	}
}

/*
 * What psl-spaced can draw around the user, whether the scenery that is chosen is ready, and whether anything has said that the
 * headset is worn. This program is not connected to it, so it asks: at the start, and after every choice until the picture is
 * there.
 */

#define ASK_AGAIN 0.5 // seconds
#define ASKS 120      // and not for ever: perhaps nobody has taken the choice

static char chosen_scenery[sizeof(settings.environment)];
static int nasked, ask_timer;
static bool asking; // the answer is on its way
static bool knows_worn;

static void ask_spaced(void *data);

// The value of a key in "\nsurroundings can=yes|no|cpu scenery=NAME ready=0|1 ..." or another line, or "": it says nothing
// about that.
static void
value_in(const char *out, const char *begin, const char *key, char *value, size_t size)
{
	char line[200] = "", *save = NULL;
	const char *at = strstr(out, begin);
	if (at) {
		snprintf(line, sizeof(line), "%.*s", (int)strcspn(at + 1, "\n"), at + 1);
	}
	value[0] = 0;
	for (char *w = strtok_r(line, " ", &save); w; w = strtok_r(NULL, " ", &save)) {
		size_t n = strlen(key);
		if (!strncmp(w, key, n) && w[n] == '=') {
			copy_str(value, size, w + n + 1);
		}
	}
}

static void
spaced_got(int st, const char *out, void *data)
{
	(void)data;
	(void)st;
	static const char around[] = "\nsurroundings ";
	char can[8], scenery[16], ready[4], worn[8];
	asking = false;
	value_in(out, "\nshell ", "worn", worn, sizeof(worn));
	if (!knows_worn && (!strcmp(worn, "0") || !strcmp(worn, "1"))) {
		knows_worn = true;
		panel_redraw(&prefs);
	}
	value_in(out, around, "can", can, sizeof(can));
	value_in(out, around, "scenery", scenery, sizeof(scenery));
	value_in(out, around, "ready", ready, sizeof(ready));
	bool draws = !strcmp(can, "yes"), late = draws && !strcmp(ready, "0");
	status_surroundings(can, late);
	if (draws && (late || strcmp(scenery, settings.environment) != 0) && ++nasked < ASKS) {
		ui_timer_stop(&ask_timer);
		ask_timer = ui_timer(ASK_AGAIN, ask_spaced, NULL);
	}
}

static void
ask_spaced(void *data)
{
	(void)data;
	ui_timer_stop(&ask_timer);
	asking = asking || ui_spawn((const char *const[]){"psl-spacectl", "status", NULL}, spaced_got, NULL);
}

static void
facts_begin(void)
{
	struct utsname u;
	os_name(facts.system, sizeof(facts.system));
	if (uname(&u) == 0) {
		snprintf(facts.kernel, sizeof(facts.kernel), "%s %s", u.sysname, u.release);
	}
	if (gethostname(facts.host, sizeof(facts.host) - 1) != 0) {
		facts.host[0] = 0;
	}
	look_again();
	ui_spawn((const char *const[]){"pacman", "-Q", "psl-desktop", "sway", "monado-pico", NULL}, packages_got, NULL);
	ui_spawn((const char *const[]){"journalctl", "--disk-usage", NULL}, logs_got, NULL);
}

// The version of a package out of the lines "name version", or "".
static void
package_version(const char *name, char *out, size_t size)
{
	size_t n = strlen(name);
	out[0] = 0;
	for (const char *p = facts.packages; *p;) {
		size_t len = strcspn(p, "\n");
		if (len > n + 1 && !strncmp(p, name, n) && p[n] == ' ') {
			char item[64];
			snprintf(item, sizeof(item), "%.*s", len - n - 1 < sizeof(item) ? (int)(len - n - 1) : 0, p + n + 1);
			copy_str(out, size, item);
			return;
		}
		p += len;
		p += *p == '\n';
	}
}

/*
 * The page. It is drawn from top to bottom every time; what is outside of the window is only measured.
 */

struct page
{
	struct panel *p;
	cairo_t *cr;
	double x, w;   // of the cards
	double y;      // where the next thing goes, in the window
	double end;    // nothing below this can be clicked
	bool stacked;
	int card;      // its number
	double card_y; // where it begins
	int row;       // of the card
	double cx, cw; // of the control in this row
	bool again;    // a card was drawn too high or too low
};

static bool
in_sight(const struct page *g, double y, double h)
{
	return y < g->p->h && y + h > CUT;
}

// A region of the page. What is above its beginning or below its end is not there; too little of a control cannot be clicked.
static void
region(const struct page *g, const char *name, enum ui_kind kind, double x, double y, double w, double h)
{
	double y0 = fmax(y, TOP), y1 = fmin(y + h, g->end);
	if (y1 - y0 >= 48) {
		ui_region(g->p, name, kind, x, y0, w, y1 - y0);
	}
}

// Small words above a card, from x on: what the cards below are about, or what is in a column
static void
small(const struct page *g, const char *text, double x, double w, enum ui_align align)
{
	if (in_sight(g, g->y, HEAD)) {
		ui_text(g->cr, text, x, g->y, w, (struct ui_text){.size = SMALL, .weight = 500, .rgb = UI_TEXT2, .align = align});
	}
}

static void
heading(struct page *g, const char *text)
{
	small(g, text, g->x + PAD, g->w - 2 * PAD, UI_LEFT);
	g->y += HEAD;
}

// The ground of a card comes before what is on it. It is made as high as the card was last time; if that is wrong now,
// everything is drawn once more.
static void
card(struct page *g)
{
	double h = g->card < CARDS ? card_h[g->card] : 0;
	g->card_y = g->y;
	g->row = 0;
	if (h > 0 && in_sight(g, g->y, h)) {
		ui_box(g->cr, g->x, g->y, g->w, h, CARD_R, UI_TILE, 0.6);
	}
}

static void
card_end(struct page *g)
{
	double h = g->y - g->card_y;
	if (g->card < CARDS && fabs(card_h[g->card] - h) > 0.01) {
		card_h[g->card] = h;
		g->again = true;
	}
	g->card++;
	g->y += PAD;
}

// One line of a card: a name, a few words about it (or NULL), and room of this width at its right end, or below the words.
// Returns the middle of the room, or NAN when the line cannot be seen.
static double
line(struct page *g, const char *name, const char *words, double room, bool below)
{
	struct ui_text t1 = {.size = 16, .weight = 600}, t2 = {.size = SMALL, .weight = 400, .rgb = UI_TEXT2, .lines = g->stacked ? 3 : 2};
	double y = g->y, x = g->x + PAD, w = g->w - 2 * PAD - (room > 0 && !below ? room + PAD : 0);
	double h2 = words && words[0] ? ui_text_height(words, w, t2) : 0;
	double h = h2 <= 0 ? LINE : h2 < 2 * SMALL ? LINE_1 : h2 < 3 * SMALL ? LINE_2 : LINE_3;
	bool first = g->row++ == 0;
	g->y += h + (below ? CONTROL_H + 8 : 0);
	if (!in_sight(g, y, g->y - y)) {
		return NAN;
	}
	if (!first) {
		cairo_rectangle(g->cr, g->x, y, g->w, 1);
		ui_color(g->cr, 0xFFFFFF, 0.14);
		cairo_fill(g->cr);
	}
	if (h2 > 0) {
		double h1 = ui_text_height(name, w, t1), top = y + (h - h1 - 2 - h2) / 2;
		ui_text(g->cr, name, x, top, w, t1);
		ui_text(g->cr, words, x, top + h1 + 2, w, t2);
	} else {
		ui_text_mid(g->cr, name, x, y + h / 2, w, t1);
	}
	return below ? g->y - PAD - CONTROL_H / 2 : y + h / 2;
}

// A setting: the room is for its control.
static double
row(struct page *g, const char *name, const char *words, double room)
{
	bool below = g->stacked && room > SWITCH;
	g->cw = fmin(room, g->w - 2 * PAD);
	g->cx = below ? g->x + PAD : g->x + g->w - PAD - g->cw;
	return line(g, name, words, room, below);
}

// Something that is only read
static void
value(struct page *g, double cy, const char *text, double w)
{
	if (!isnan(cy)) {
		ui_text_mid(g->cr, text, g->x + g->w - PAD - w, cy, w,
		            (struct ui_text){.size = SMALL, .weight = 500, .rgb = UI_TEXT2, .align = UI_RIGHT, .lines = 2});
	}
}

static void
fact(struct page *g, const char *name, const char *text)
{
	double w = fmin(ceil(ui_text_width(text, (struct ui_text){.size = SMALL, .weight = 500})) + 1, g->w / 2);
	value(g, line(g, name, NULL, w, false), text, w);
}

struct choice
{
	const char *value, *en, *zh;
};

// One of a few values. The region of value k is "<key>:<k>".
static void
choice(struct page *g, double cy, const char *key, const struct choice *c, int n, const char *now)
{
	if (isnan(cy)) {
		return;
	}
	double x = g->cx, y = cy - CONTROL_H / 2, each = (g->cw - 8) / n;
	ui_box(g->cr, x, y, g->cw, CONTROL_H, CONTROL_H / 2, UI_TILE, 1);
	for (int i = 0; i < n; i++) {
		char name[32];
		snprintf(name, sizeof(name), "%s:%d", key, i);
		double left = x + 4 + i * each;
		bool on = !strcmp(c[i].value, now), down = ui_down(g->p, name);
		region(g, name, UI_BUTTON, left, y, each, CONTROL_H);
		if (on || down) {
			ui_box(g->cr, left, y + 4, each, CONTROL_H - 8, 24, on ? UI_ACCENT : UI_TILE_HOT, 1);
		}
		ui_text_mid(g->cr, T(c[i].en, c[i].zh), left + 4, cy, each - 8, (struct ui_text){.size = 16, .weight = on ? 600 : 500, .align = UI_CENTER});
	}
}

// A switch that ends at this x
static void
toggle(struct page *g, const char *name, double right, double cy, bool on, bool faint)
{
	if (isnan(cy)) {
		return;
	}
	double x = right - SWITCH, y = cy - 20, a = faint ? 0.45 : 1;
	region(g, name, UI_BUTTON, x - 8, cy - 28, SWITCH + 16, 56);
	ui_box(g->cr, x, y, SWITCH, 40, 20, on ? UI_ACCENT : ui_down(g->p, name) ? UI_TILE_HOT : UI_TILE, a);
	cairo_arc(g->cr, x + (on ? 52 : 20), cy, 16, 0, 2 * M_PI);
	ui_color(g->cr, on ? UI_TEXT : UI_TEXT2, a);
	cairo_fill(g->cr);
}

// As ui_slider(), but its region ends with the window.
static void
slide(struct page *g, double cy, const char *name, const char *icon, double value)
{
	if (isnan(cy)) {
		return;
	}
	double x = slider_x = g->cx, w = slider_w = g->cw, y = cy - CONTROL_H / 2, bar = CONTROL_H - 8;
	bool down = ui_down(g->p, name);
	region(g, name, UI_SLIDER, x, y, w, CONTROL_H);
	ui_box(g->cr, x, y, w, CONTROL_H, CONTROL_H / 2, down ? UI_TILE_HOT : UI_TILE, 1);
	ui_box(g->cr, x + 4, y + 4, bar + value * (w - 8 - bar), bar, bar / 2, UI_ACCENT, 1);
	ui_icon(g->cr, icon, x + CONTROL_H / 2, cy, 24, UI_TEXT, 1);
	if (down) {
		ui_ring(g->cr, x, y, w, CONTROL_H, CONTROL_H / 2);
	}
}

static const struct choice languages[] = {{"auto", "System", "跟随系统"}, {"zh", "Chinese", "中文"}, {"en", "English", "英文"}};
static const struct choice pointings[] = {{"eyes", "Eyes", "眼睛"}, {"head", "Head", "头"}};
static const struct choice pinches[] = {{"light", "Light", "轻"}, {"standard", "Standard", "标准"}, {"firm", "Firm", "用力"}};
static const struct choice sizes[] = {{"large", "Large", "大"}, {"medium", "Medium", "中"}, {"small", "Small", "小"}};
static const struct choice pictures[] = {{"window", "Window", "当前窗口"}, {"view", "Whole view", "整个视野"}};
static const struct choice keyboards[] = {{"auto", "By itself", "自己出来"}, {"asked", "When called", "叫了才来"}};
static const struct choice typings[] = {{"auto", "Auto", "跟随语言"}, {"zh", "Chinese", "中文"}, {"en", "English", "英文"}};
static const struct
{
	const char *key;
	const struct choice *c;
	int n;
	char *field;
	size_t size;
} choices[] = {
    {"language", languages, N(languages), settings.language, sizeof(settings.language)},
    {"pointing", pointings, N(pointings), settings.pointing, sizeof(settings.pointing)},
    {"pinch", pinches, N(pinches), settings.pinch, sizeof(settings.pinch)},
    {"window_size", sizes, N(sizes), settings.window_size, sizeof(settings.window_size)},
    {"picture", pictures, N(pictures), settings.picture, sizeof(settings.picture)},
    {"keyboard", keyboards, N(keyboards), settings.keyboard, sizeof(settings.keyboard)},
    {"typing", typings, N(typings), settings.typing, sizeof(settings.typing)},
};

// A setting that is one of them
static void
pick(struct page *g, const char *key, const char *name, const char *words)
{
	for (int i = 0; i < N(choices); i++) {
		if (!strcmp(choices[i].key, key)) {
			double cy = row(g, name, words, choices[i].n == 2 ? TWO : THREE);
			choice(g, cy, key, choices[i].c, choices[i].n, choices[i].field);
		}
	}
}

// Something that is done when it is clicked, and is no setting. Number k of n beside each other in the room of buttons(n).
static double
buttons(int n)
{
	return n * (BUTTON + 8) - 8;
}

static void
button(struct page *g, double cy, const char *region_name, const char *text, int k)
{
	if (isnan(cy)) {
		return;
	}
	double x = g->cx + k * (BUTTON + 8), y = cy - CONTROL_H / 2;
	region(g, region_name, UI_BUTTON, x, y, BUTTON, CONTROL_H);
	ui_box(g->cr, x, y, BUTTON, CONTROL_H, CONTROL_H / 2, ui_down(g->p, region_name) ? UI_TILE_HOT : UI_TILE, 1);
	ui_text_mid(g->cr, text, x + 8, cy, BUTTON - 16, (struct ui_text){.size = 16, .weight = 600, .align = UI_CENTER});
}

static void
network(struct page *g)
{
	char state[256];
	bool fixed = !status.has_wifi || status.wifi_fixed;
	if (!status.has_wifi) {
		copy_str(state, sizeof(state), T("This device has no wireless adapter", "这台设备没有无线网卡"));
	} else if (!status.wifi_on) {
		copy_str(state, sizeof(state), T("Off", "已关闭"));
	} else if (!status.wifi_bars) {
		copy_str(state, sizeof(state), T("Not connected", "未连接"));
	} else {
		copy_str(state, sizeof(state), status.wifi_name[0] ? status.wifi_name : T("Connected", "已连接"));
	}
	if (status.has_wifi && fixed) {
		size_t n = strlen(state);
		copy_str(state + n, sizeof(state) - n, T(". This system does not let you switch it here", "。系统不允许在这里开关"));
	}
	card(g);
	toggle(g, "wifi", g->x + g->w - PAD, row(g, T("Wi-Fi", "WLAN"), state, SWITCH), status.has_wifi && status.wifi_on, fixed);
	card_end(g);
	card(g);
	fact(g, T("Address", "地址"), facts.addresses[0] ? facts.addresses : T("None", "没有"));
	fact(g, T("Name of this device", "这台设备的名字"), facts.host);
	card_end(g);
}

static void
interaction(struct page *g)
{
	bool calibrated = settings.eyes[0];
	card(g);
	pick(g, "pointing", T("Pointing", "指向方式"),
	     T("What you look at, or where your head points. Without eye data it is the head.", "看着哪里，或者头朝着哪里。\n眼睛没有数据时临时用头。"));
	pick(g, "pinch", T("Pinch", "捏合力度"),
	     T("How close the finger tips come:\nlight 2.5 cm, standard 1.5, firm 1.", "两个指尖离多近算捏住：\n轻 2.5 厘米，标准 1.5，用力 1。"));
	double cy = row(g, T("Calibration of the eyes", "校准眼睛"),
	                calibrated ? T("Calibrated. Once more, if what lights up is beside what you look at.", "校准过了。看着一处，亮的却是旁边时，\n再校准一次。")
	                           : T("Not calibrated. Do it if what lights up is\nbeside what you look at.", "还没有校准。看着一处，亮的却是旁边时，校准一下。"),
	                buttons(calibrated ? 2 : 1));
	button(g, cy, "run:eyes", calibrated ? T("Once more", "重新校准") : T("Calibrate", "校准"), 0);
	if (calibrated) {
		button(g, cy, "clear:eyes", T("Without it", "不用校准"), 1);
	}
	card_end(g);
}

/*
 * The keys that the shell takes from a real keyboard (sway-shell.conf; Esc: hold.c), one list for what belongs together.
 */

#define KEYS 3
struct shortcut
{
	const char *caps[KEYS], *also[KEYS], *en, *zh; // also: other keys that do the same
};
static const struct shortcut panel_keys[] = {
    {{"Super", "H"}, {"Ctrl", "Esc"}, "Home", "主页"},
    {{"Super", "D"}, {0}, "The dock comes in front of you", "程序坞到面前来"},
    {{"Super", "C"}, {0}, "Control centre", "控制中心"},
    {{"Super", "N"}, {0}, "Notifications", "通知中心"},
    {{"Super", "Tab"}, {0}, "Tasks", "任务中心"},
    {{"Super", "S"}, {0}, "Spaces", "平行空间"},
    {{"Esc"}, {0}, "Close the panel that is open", "关掉开着的面板"},
};
static const struct shortcut window_keys[] = {
    {{"Super", "↑"}, {0}, "Only this window. Once more: all of them again", "只留这个窗口，再按一次都回来"},
    {{"Super", "↓"}, {0}, "Minimise the window", "窗口最小化"},
    {{"Super", "W"}, {0}, "Close the window", "关闭窗口"},
    {{"Super", "R"}, {0}, "Put the windows in front of you", "把窗口放回面前"},
};
static const struct shortcut space_keys[] = {
    {{"Super", "Ctrl", "← →"}, {0}, "Another space", "换空间"},
    {{"Super", "L"}, {0}, "See the room", "看房间"},
    {{"Super", "Shift", "L"}, {0}, "Lock", "锁定"},
};
static const struct shortcut other_keys[] = {
    {{"Super", "K"}, {0}, "On-screen keyboard", "屏幕键盘"},
    {{"Super", "Space"}, {0}, "Type Chinese or English", "切换中英文"},
    {{"Print"}, {0}, "Snapshot", "截屏"},
    {{"Shift", "Print"}, {0}, "Snapshot of the whole view", "截整个视野"},
};

// Keys as they stand on a keyboard, from right to left. Returns where the first of them begins.
static double
keys(const struct page *g, double cy, const char *const caps[KEYS], double right)
{
	struct ui_text style = {.size = SMALL, .weight = 600, .align = UI_CENTER};
	for (int i = KEYS - 1; i >= 0; i--) {
		if (!caps[i]) {
			continue;
		}
		const char *text = !strcmp(caps[i], "Space") ? T("Space", "空格") : caps[i];
		double w = fmax(40, ceil(ui_text_width(text, style)) + 24);
		right -= w;
		if (!isnan(cy)) {
			ui_box(g->cr, right, cy - 18, w, 36, 10, UI_TILE, 1);
			ui_text_mid(g->cr, text, right, cy, w, style);
		}
		right -= 8;
	}
	return right + 8;
}

static void
shortcuts(struct page *g, const struct shortcut *k, int n)
{
	const char *between = T("or", "或");
	struct ui_text t = {.size = SMALL, .weight = 500, .rgb = UI_TEXT2};
	double w = ceil(ui_text_width(between, t));
	card(g);
	for (int i = 0; i < n; i++, k++) {
		bool two = k->also[0];
		double also = two ? -keys(g, NAN, k->also, 0) : 0, all = also + (two ? w + 24 : 0) - keys(g, NAN, k->caps, 0); // how wide
		// In a narrow card they stand below a name that has no room beside them.
		const char *name = T(k->en, k->zh);
		bool below = g->stacked && ui_text_width(name, (struct ui_text){.size = 16, .weight = 600}) > g->w - 3 * PAD - all;
		double cy = line(g, name, NULL, all, below), right = below ? g->x + PAD + all : g->x + g->w - PAD;
		if (isnan(cy)) {
			continue;
		}
		if (two) {
			keys(g, cy, k->also, right);
			ui_text_mid(g->cr, between, right - also - 12 - w, cy, w + 1, t);
		}
		keys(g, cy, k->caps, right - (two ? also + w + 24 : 0));
	}
	card_end(g);
}

static void
keyboard(struct page *g)
{
	card(g);
	pick(g, "keyboard", T("On-screen keyboard", "屏幕键盘"),
	     T("By itself in a text field, if there is no real keyboard, or only when it is called.", "点进输入框时自己出来（接着真键盘时除外），\n或者只在叫它的时候出来。"));
	pick(g, "typing", T("Typing", "打字"),
	     T("What letters become. The key 中/英 and Super + Space change it, too.", "字母算拼音还是英文。\n按中/英键或者 Super + 空格也能换。"));
	card_end(g);
	g->y += HEAD_GAP;
	heading(g, T("Shortcuts on a real keyboard", "真键盘的快捷键"));
	shortcuts(g, panel_keys, N(panel_keys));
	shortcuts(g, window_keys, N(window_keys));
	shortcuts(g, space_keys, N(space_keys));
	shortcuts(g, other_keys, N(other_keys));
}

/*
 * The sceneries (6.6), and none of them: cards with a small picture and the name below. The pictures are computed one after
 * the other when the window is there already.
 */

#define VIEW_PX 384 // how wide they are computed: enough for the widest card at two pixels per dp
#define VIEW_PY 216
#define VIEW_FOV 1.5f // a good 85 degrees
#define VIEW_GAP 16.0
#define VIEW_NAME 30.0 // for the name below

static void
view_ready(void)
{
	panel_redraw(&prefs);
}

static void
views_begin(void *data)
{
	(void)data;
	views_make(VIEW_PX, VIEW_PY, VIEW_FOV, view_ready);
}

// All in one line, or in two or three when they would be too small.
static int
view_columns(const struct page *g)
{
	int n = env_count() + 1, c = n;
	while (c > 2 && (g->w - 2 * PAD + VIEW_GAP) / c - VIEW_GAP < 104) {
		c = (c + 1) / 2;
	}
	return c;
}

static double
view_width(const struct page *g)
{
	int c = view_columns(g);
	return (g->w - 2 * PAD - (c - 1) * VIEW_GAP) / c;
}

static void
view_card(struct page *g, int k, double x, double y, double w)
{
	bool off = k == env_count();
	const char *id = off ? "none" : env_info(k)->id;
	double h = w * VIEW_PY / VIEW_PX;
	bool now = !strcmp(settings.environment, id);
	char name[32];
	snprintf(name, sizeof(name), "environment:%s", id);
	region(g, name, UI_BUTTON, x, y, w, h + VIEW_NAME);
	if (off || !view_draw(g->cr, k, x, y, w, h, 14)) {
		ui_box(g->cr, x, y, w, h, 14, UI_TILE, 1);
	}
	if (off) {
		ui_icon(g->cr, "room", x + w / 2, y + h / 2, 32, UI_TEXT2, 1);
	}
	if (now || ui_down(g->p, name)) {
		ui_round(g->cr, x - 4.5, y - 4.5, w + 9, h + 9, 18.5);
		ui_color(g->cr, now ? UI_RING : UI_TILE_HOT, 1);
		cairo_set_line_width(g->cr, 3);
		cairo_stroke(g->cr);
	}
	const char *label = off ? T("Off", "关") : T(env_info(k)->en, env_info(k)->zh);
	ui_text(g->cr, now && !off ? status_scenery(label) : label, x, y + h + 9, w,
	        (struct ui_text){.size = 14, .weight = now ? 600 : 500, .rgb = now ? UI_TEXT : UI_TEXT2, .align = UI_CENTER});
}

static void
sceneries(struct page *g)
{
	char words[200];
	const char *missing = status_no_scenery();
	snprintf(words, sizeof(words), T("%s. You would not see it.", "%s，选了也看不到。"), missing ? missing : "");
	row(g, T("Scenery", "环境"), missing ? words : T("Your surroundings become a picture. The immersion says how far it opens.", "把四周换成一张图，张开多大看沉浸度。"), 0);
	int c = view_columns(g), n = env_count() + 1;
	double w = view_width(g), h = ceil(w * VIEW_PY / VIEW_PX) + VIEW_NAME + VIEW_GAP;
	for (int k = 0; k < n; k++) {
		double y = g->y + k / c * h;
		if (in_sight(g, y - 6, h)) {
			view_card(g, k, g->x + PAD + k % c * (w + VIEW_GAP), y, w);
		}
	}
	g->y += (n + c - 1) / c * h;
}

static void
windows_and_space(struct page *g)
{
	card(g);
	sceneries(g);
	double cy = row(g, T("Immersion", "沉浸度"),
	                T("How far the scenery opens, how dark the room is. Or turn the crown.", "环境张开多大；没有环境时，\n房间有多暗。也可以转旋钮。"), THREE);
	slide(g, cy, "immersion", "immersion", settings.immersion);
	if (status.has_light) {
		slide(g, row(g, T("Brightness", "亮度"), NULL, THREE), "light", "sun", status.light);
	} else {
		row(g, T("Brightness", "亮度"), T("The brightness of this display cannot be changed here.", "这块屏幕的亮度不能在这里调。"), 0);
	}
	card_end(g);
	card(g);
	pick(g, "window_size", T("Window size", "窗口大小"),
	     T("Windows, home and dock look larger or smaller. The pixels stay.", "窗口、主页和程序坞一起变大变小，\n应用的像素尺寸不变。"));
	cy = row(g, T("Animations", "动画"),
	         T("Windows and panels fade in and out and slide to their places.", "窗口和面板慢慢出现、消失，换地方时滑过去。"), SWITCH);
	toggle(g, "motion", g->x + g->w - PAD, cy, settings.motion, false);
	card_end(g);
	card(g);
	pick(g, "picture", T("Snapshot", "截屏"),
	     T("Of the window in use, or of everything in view. The real room is not in it.", "截当前窗口，还是眼前的整个视野。\n真实的房间不会拍进去。"));
	card_end(g);
}

static void
general(struct page *g)
{
	card(g);
	pick(g, "language", T("Language", "语言"), T("Applications that are opened from now on speak it, too.", "以后从外壳打开的应用也用它，\n已经开着的不变。"));
	card_end(g);
	card(g);
	double cy = row(g, T("Set up once more", "再走一遍首次设置"),
	                T("Language, how to wear it, the eyes, two pages of practice.", "语言，怎么戴，校准眼睛，还有两页练习。"), buttons(1));
	button(g, cy, "run:setup", T("Begin", "开始"), 0);
	cy = row(g, T("Lessons", "教程"),
	         T("Open, move and close a window, and type. Three minutes.", "打开、移动、关掉窗口，再打几个字，两三分钟。"), buttons(1));
	button(g, cy, "run:lessons", T("Begin", "开始"), 0);
	card_end(g);
}

static void
notifications(struct page *g)
{
	card(g);
	double cy = row(g, T("Do not disturb", "勿扰模式"),
	                T("New ones only go to Notifications, nothing pops up.\nUrgent ones pop up all the same.",
	                  "新通知只进通知中心，不弹出来。\n应用标成紧急的，照样弹出来。"),
	                SWITCH);
	toggle(g, "dnd", g->x + g->w - PAD, cy, settings.dnd, false);
	card_end(g);
}

static void
sound(struct page *g)
{
	const char *speaker = status.muted || status.volume <= 0 ? "volume-off" : status.volume < 0.5 ? "volume-low" : "volume";
	card(g);
	if (status.has_volume) {
		slide(g, row(g, T("Volume", "音量"), NULL, THREE), "volume", speaker, status.muted ? 0 : status.volume);
	} else {
		row(g, T("Volume", "音量"), T("There is no sound device.", "没有声音设备。"), 0);
	}
	card_end(g);
}

static void
size_words(double bytes, char *out, size_t size)
{
	if (bytes >= 1e9) {
		snprintf(out, size, "%.1f GB", bytes / 1e9);
	} else {
		snprintf(out, size, "%.0f MB", bytes / 1e6);
	}
}

static void
disk_row(struct page *g, const char *name, double used, double size)
{
	char a[24], b[24], words[96];
	size_words(used, a, sizeof(a));
	size_words(size, b, sizeof(b));
	snprintf(words, sizeof(words), T("%s of %s in use", "已用 %s，共 %s"), a, b);
	double cy = row(g, name, words, THREE);
	if (!isnan(cy)) {
		double part = size > 0 ? used / size : 0;
		ui_box(g->cr, g->cx, cy - 6, g->cw, 12, 6, UI_TILE, 1);
		ui_box(g->cr, g->cx, cy - 6, fmax(12, part * g->cw), 12, 6, part > 0.9 ? UI_DANGER : UI_ACCENT, 1);
	}
}

static void
storage(struct page *g)
{
	card(g);
	disk_row(g, T("System", "系统"), facts.root_used, facts.root_size);
	if (facts.home_size > 0) {
		disk_row(g, T("Personal files", "个人文件"), facts.home_used, facts.home_size);
	}
	if (facts.logs > 0) {
		char logs[24];
		size_words(facts.logs, logs, sizeof(logs));
		fact(g, T("Logs", "日志"), logs);
	}
	card_end(g);
}

#define SIZE_W 76.0  // the last window size
#define APP_ICON 40.0

static void
applications(struct page *g)
{
	int n = 0;
	// In a narrow window there is only room for the name and the two switches.
	double right = g->x + g->w - PAD, dock = right - (g->stacked ? 0 : SIZE_W + 20), home = dock - SWITCH - 24;
	double name_x = g->x + PAD + (g->stacked ? 0 : APP_ICON + 12);
	small(g, T("Applications", "应用"), g->x + PAD, home - SWITCH - 24 - g->x - PAD, UI_LEFT);
	small(g, T("Home", "主页"), home - SWITCH - 12, SWITCH + 24, UI_CENTER);
	small(g, T("Dock", "程序坞"), dock - SWITCH - 12, SWITCH + 24, UI_CENTER);
	if (!g->stacked) {
		small(g, T("Last size", "上次的大小"), right - SIZE_W, SIZE_W, UI_RIGHT);
	}
	g->y += HEAD;
	card(g);
	nrow_apps = 0;
	for (int i = 0; i < napps; i++) {
		struct app *a = &apps[i];
		if (list_has(settings.hide, a->id)) {
			continue;
		}
		n++;
		double cy = line(g, "", NULL, 0, false);
		if (isnan(cy) || nrow_apps >= SHOWN_APPS) {
			continue;
		}
		int k = nrow_apps++;
		char name[32], size[32];
		copy_str(row_app[k], sizeof(row_app[k]), a->id);
		if (!g->stacked) {
			ui_app_icon(g->cr, a->icon, a->name, g->x + PAD + APP_ICON / 2, cy, APP_ICON);
		}
		ui_text_mid(g->cr, a->name, name_x, cy, home - SWITCH - 16 - name_x, (struct ui_text){.size = 16, .weight = 600, .lines = 2});
		snprintf(name, sizeof(name), "library:%d", k);
		toggle(g, name, home, cy, !a->hidden, false);
		snprintf(name, sizeof(name), "dock:%d", k);
		toggle(g, name, dock, cy, app_pinned(a), false);
		if (!g->stacked) {
			snprintf(size, sizeof(size), "%d×%d", a->w, a->h);
			value(g, cy, size, SIZE_W);
		}
	}
	if (!n) {
		line(g, T("There are no applications", "没有应用"), NULL, 0, false);
	}
	card_end(g);
}

/*
 * The lock (6.9). The PIN is typed on the pad in front of the user, never in this window.
 */

static const struct choice afters[] = {{"0", "At once", "马上"}, {"5", "5 s", "5 秒"}, {"60", "1 min", "1 分钟"}, {"300", "5 min", "5 分钟"}};
static bool has_pin;

static void
lock(struct page *g)
{
	card(g);
	double cy = row(g, T("PIN", "锁屏密码"),
	                has_pin ? T("Four digits. They are asked for at start-up and whenever the headset is locked.", "四位数字，开机时、锁了以后都要输。")
	                        : T("There is none yet: whoever puts the headset on can use everything in it.", "还没有设，谁戴上头显都能用里面的东西。"),
	                buttons(has_pin ? 2 : 1));
	button(g, cy, "run:pin set", has_pin ? T("Change", "更改") : T("Set", "设置"), 0);
	if (has_pin) {
		button(g, cy, "run:pin remove", T("Remove", "去掉"), 1);
	}
	cy = row(g, T("Lock after taking it off", "摘下多久以后锁"),
	         knows_worn ? T("If you put it on again before that, no PIN is needed.", "在这以前戴回来，不用输密码。")
	                    : T("This device does not say yet whether it is worn.", "这台设备还不会说有没有戴着。"),
	         FOUR);
	char now[12];
	snprintf(now, sizeof(now), "%d", settings.lock_after);
	struct page grey = *g;
	grey.end = knows_worn ? g->end : 0; // it cannot be clicked
	cairo_push_group(g->cr);
	choice(&grey, cy, "lock_after", afters, N(afters), now);
	cairo_pop_group_to_source(g->cr);
	cairo_paint_with_alpha(g->cr, knows_worn ? 1 : 0.45);
	card_end(g);
}

static void
about(struct page *g)
{
	static const struct
	{
		const char *package, *en, *zh;
	} parts[] = {{"psl-desktop", "Shell", "外壳"}, {"sway", "Compositor (sway)", "合成器（sway）"}, {"monado-pico", "OpenXR runtime (Monado)", "OpenXR 运行时（Monado）"}};
	char version[64];
	card(g);
	fact(g, T("System", "系统"), facts.system);
	fact(g, T("Kernel", "内核"), facts.kernel);
	for (int i = 0; i < N(parts); i++) {
		package_version(parts[i].package, version, sizeof(version));
		fact(g, T(parts[i].en, parts[i].zh), version[0] ? version : "–");
	}
	card_end(g);
	card(g);
	row(g, T("Licences", "许可"), T("The shell is free software under the Boost Software License 1.0. The licences of all packages are in /usr/share/licenses.",
	    "外壳是自由软件，用 Boost 软件许可 1.0。每个软件包的许可在 /usr/share/licenses。"), 0);
	card_end(g);
}

static void (*const contents[])(struct page *g) = {network, interaction, keyboard, windows_and_space, general, notifications, sound, applications, lock, storage, about};
_Static_assert(sizeof(contents) / sizeof(contents[0]) == sizeof(groups) / sizeof(groups[0]), "every group has its contents");

static double
scroll_end(void)
{
	return fmax(0, page_h - prefs.h);
}

// Another name than one of these changes nothing.
static void
group_open(const char *id)
{
	for (int i = 0; i < NGROUPS; i++) {
		if (!strcmp(groups[i].id, id)) {
			place.group = i;
			place.above = 0;
			panel_redraw(&prefs);
		}
	}
}

// The group on top is the last one whose beginning has come up nearly as far as TOP.
static void
group_look(void)
{
	place.group = 0;
	for (int i = 0; i < NGROUPS; i++) {
		place.group = groups[i].y - scroll <= TOP + 40 ? i : place.group;
	}
	place.above = scroll - (groups[place.group].y - TOP);
}

static void
scroll_to(double y)
{
	scroll = fmax(0, fmin(scroll_end(), y));
	group_look();
	panel_redraw(&prefs);
}

// The ground over what goes out of sight: all of it at y0, nothing any more at y1. It is drawn from top to bottom.
static void
veil(cairo_t *cr, double x, double w, double top, double bottom, double y0, double y1)
{
	cairo_pattern_t *fade = cairo_pattern_create_linear(0, y0, 0, y1);
	for (int i = 0; i < 2; i++) {
		cairo_pattern_add_color_stop_rgba(fade, i, (UI_PLATE >> 16) / 255.0, (UI_PLATE >> 8 & 255) / 255.0, (UI_PLATE & 255) / 255.0, 1 - i);
	}
	cairo_rectangle(cr, x, top, w, bottom - top);
	cairo_set_source(cr, fade);
	cairo_fill(cr);
	cairo_pattern_destroy(fade);
}

static void
navigation(struct panel *p, cairo_t *cr)
{
	static int shown = -1; // the list has been moved so that this one can be seen, in a window of this height
	static double shown_h;
	int now = place.group;
	double y = TOP, top[NGROUPS];
	for (int i = 0; i < NGROUPS; i++) {
		y += i > 0 && groups[i].part != groups[i - 1].part ? PART_GAP - ITEM_GAP : 0;
		top[i] = y;
		y += ITEM_H + ITEM_GAP;
	}
	double more = fmax(0, y - p->h);
	if (now != shown || p->h != shown_h) {
		shown = now;
		shown_h = p->h;
		if (top[now] - nav < TOP) {
			nav = top[now] - TOP;
		}
		for (int i = 0; i <= now && top[now] + ITEM_H - nav > p->h; i++) {
			nav = fmax(nav, top[i] - TOP); // by whole lines
		}
	}
	nav = fmax(0, fmin(more, nav));
	if (more > 0) {
		ui_region(p, "list", UI_SCROLL, 0, 0, NAV_W, p->h);
	}
	for (int i = 0; i < NGROUPS; i++) {
		char name[32];
		snprintf(name, sizeof(name), "group:%s", groups[i].id);
		y = top[i] - nav;
		// The gap belongs to the lines, so that one that is nearly in sight can be clicked, too.
		double y0 = fmax(TOP, y) - ITEM_GAP / 2, y1 = fmin(p->h, y + ITEM_H + ITEM_GAP / 2);
		if (y1 - y0 >= 48) {
			ui_region(p, name, UI_BUTTON, ITEM_X, y0, ITEM_W, y1 - y0);
		}
		if (i == now || ui_down(p, name)) {
			ui_box(cr, ITEM_X, y, ITEM_W, ITEM_H, ITEM_H / 2, ui_down(p, name) ? UI_TILE_HOT : UI_TILE, 1);
		}
		ui_box(cr, ITEM_X + 8, y + 10, 28, 28, 14, UI_TILE_HOT, 1);
		ui_icon(cr, groups[i].icon, ITEM_X + 22, y + ITEM_H / 2, 18, UI_TEXT, 1);
		ui_text_mid(cr, T(groups[i].en, groups[i].zh), ITEM_X + 52, y + ITEM_H / 2, ITEM_W - 60, (struct ui_text){.size = 16, .weight = i == now ? 600 : 500});
	}
	// Where it goes on there is a small arrow beside it.
	veil(cr, 0, NAV_W, 0, TOP, CUT, TOP);
	if (nav > 0) {
		ui_icon(cr, "chevron-up", ITEM_X + ITEM_W + 16, TOP + 8, 20, UI_TEXT2, 1);
	}
	if (nav < more) {
		ui_icon(cr, "chevron-down", ITEM_X + ITEM_W + 16, p->h - 12, 20, UI_TEXT2, 1);
	}
	ui_text_mid(cr, T("Settings", "设置"), ITEM_X + 8, TITLE_Y, NAV_W - ITEM_X - 8, (struct ui_text){.size = 28, .weight = 700});
}

// The name of the group on top stands still. What goes up on the page disappears below it.
static void
title(const struct page *g)
{
	veil(g->cr, NAV_W, g->p->w - NAV_W, 0, TOP, CUT, TOP);
	const struct group *now = &groups[place.group];
	ui_text_mid(g->cr, T(now->en, now->zh), g->x, TITLE_Y, g->w, (struct ui_text){.size = 24, .weight = 700, .align = UI_CENTER});
}

// This program has one window. What the shell says in a panel of its own stands here in a line over the end of the page.
static char said[200];
static int said_timer;

static void
say_no_more(void *data)
{
	(void)data;
	said_timer = 0;
	said[0] = 0;
	panel_redraw(&prefs);
}

static void
say(const char *text)
{
	copy_str(said, sizeof(said), text);
	ui_timer_stop(&said_timer);
	said_timer = ui_timer(4, say_no_more, NULL);
	panel_redraw(&prefs);
}

// Below it nothing of the page can be seen, and so it cannot be clicked either.
static double
message_top(const struct panel *p)
{
	return p->h - 16 - MESSAGE;
}

static void
message(const struct page *g)
{
	bool failed = settings_failed();
	const char *text = failed ? T("The shell does not answer. Changes have no effect now.", "外壳没有回答，现在改的不会生效。") : said;
	double y = message_top(g->p);
	if (text[0]) {
		ui_box(g->cr, g->x, y, g->w, MESSAGE, CARD_R, failed ? UI_PLATE : UI_TILE_HOT, 1);
		if (failed) {
			ui_box(g->cr, g->x, y, g->w, MESSAGE, CARD_R, UI_WARN, 0.25);
		}
		ui_text_mid(g->cr, text, g->x + 24, y + MESSAGE / 2, g->w - 48, (struct ui_text){.size = 14, .weight = 600, .lines = 2});
	}
}

static void
draw(struct panel *p, cairo_t *cr)
{
	double right = p->w - NAV_W, side = fmax(SIDE_MIN, fmin(SIDE, (right - CARD_W) / 2));
	bool line_there = settings_failed() || said[0];
	struct page g;
	for (int round = 0; round < 4; round++) {
		g = (struct page){.p = p, .cr = cr, .x = NAV_W + side, .w = right - 2 * side, .y = TOP - scroll, .end = line_there ? message_top(p) : p->h};
		g.stacked = g.w < STACKED;
		ui_regions_clear(p);
		ui_color(cr, UI_PLATE, 1);
		cairo_paint(cr);
		ui_region(p, "page", UI_SCROLL, NAV_W, 0, right, p->h);
		for (int i = 0; i < NGROUPS; i++) {
			g.y += i > 0 ? HEAD_GAP : 0;
			if (i > 0 && contents[i] != applications) { // that has a line with the names of its columns there
				heading(&g, T(groups[i].en, groups[i].zh));
			}
			groups[i].y = g.y + scroll;
			contents[i](&g);
		}
		// Every group can come up to TOP, the last one, too. The line at the bottom covers the end of the page.
		double length = g.y - PAD + END + scroll + (settings_failed() ? MESSAGE + PAD : 0);
		page_h = fmax(length, groups[NGROUPS - 1].y - TOP + p->h);
		double to = fmax(0, fmin(scroll_end(), groups[place.group].y - TOP + place.above));
		if (!g.again && fabs(to - scroll) < 0.01) {
			break;
		}
		scroll = to; // something on it has become higher or lower, or the window has: once more from there
	}
	if (place.above != 0) {
		group_look(); // the page may have become shorter
	}
	title(&g);
	navigation(p, cr);
	message(&g);
}

/*
 * Who opens the settings at a group writes its name into this file just before that (9.9).
 */

#define PAGE_FILE "settings-page"
#define PAGE_OLD 60 // seconds: whoever wrote it has not got the window then

static char page_file[256];

static void
page_look(bool begins)
{
	struct stat s;
	if (!page_file[0] || stat(page_file, &s) != 0) {
		return;
	}
	char *text = read_file(page_file, 63);
	unlink(page_file);
	if (text && !(begins && time(NULL) - s.st_mtime >= PAGE_OLD)) {
		text[strcspn(text, " \t\r\n")] = 0;
		group_open(text);
	}
	free(text);
}

static void
on_page_file(int fd, short revents, void *data)
{
	(void)revents;
	(void)data;
	char buf[4096] __attribute__((aligned(__alignof__(struct inotify_event))));
	bool there = false;
	for (ssize_t n; (n = read(fd, buf, sizeof(buf))) > 0;) {
		for (char *p = buf; p < buf + n; p += sizeof(struct inotify_event) + ((struct inotify_event *)(void *)p)->len) {
			const struct inotify_event *e = (struct inotify_event *)(void *)p;
			there = there || (e->len && !strcmp(e->name, PAGE_FILE));
		}
	}
	if (there) {
		page_look(false);
	}
}

static void
page_begin(void)
{
	const char *rt = getenv("XDG_RUNTIME_DIR");
	char dir[200];
	if (!rt || snprintf(dir, sizeof(dir), "%s/psl-desktop", rt) >= (int)sizeof(dir)) {
		return;
	}
	snprintf(page_file, sizeof(page_file), "%s/%s", dir, PAGE_FILE);
	int fd = inotify_init1(IN_NONBLOCK | IN_CLOEXEC);
	if (fd >= 0 && inotify_add_watch(fd, dir, IN_MOVED_TO | IN_CLOSE_WRITE) >= 0) {
		ui_watch(fd, POLLIN, on_page_file, NULL);
	} else if (fd >= 0) {
		close(fd);
	}
	page_look(true); // after it is watched: nothing is missed
}

/*
 * What is clicked.
 */

static struct app *
app_of_row(const char *number)
{
	int k = atoi(number);
	return k >= 0 && k < nrow_apps ? app_find(row_app[k]) : NULL;
}

static void
set_slider(const char *region, double x)
{
	double v = ui_slider_at(x, slider_x, slider_w, CONTROL_H);
	if (!strcmp(region, "immersion")) {
		settings.immersion = round(v * 1000) / 1000;
		settings_changed();
	} else if (!strcmp(region, "volume")) {
		status_set_volume(v);
	} else if (!strcmp(region, "light")) {
		status_set_light(v);
	}
	panel_redraw(&prefs);
}

static void
shell_asked(int st, const char *out, void *data)
{
	(void)out;
	(void)data;
	if (!WIFEXITED(st) || WEXITSTATUS(st) != 0) {
		say(T("The shell does not answer.", "外壳没有回答。"));
	}
}

static void
click(struct panel *p, const char *region, double x, double y)
{
	(void)y;
	const char *colon = strchr(region, ':');
	struct app *a;
	if (!strncmp(region, "group:", 6)) {
		group_open(region + 6);
	} else if (!strncmp(region, "library:", 8)) {
		if ((a = app_of_row(region + 8))) {
			app_hide(a, !a->hidden);
		}
	} else if (!strncmp(region, "dock:", 5)) {
		if ((a = app_of_row(region + 5))) {
			app_pin(a, !app_pinned(a));
		}
	} else if (!strncmp(region, "environment:", 12)) {
		settings_environment(region + 12);
	} else if (!strncmp(region, "run:", 4)) { // the shell does it, in front of the user and not in this window
		ui_spawn((const char *const[]){"psl-spacectl", "shell", region + 4, NULL}, shell_asked, NULL);
	} else if (!strncmp(region, "lock_after:", 11)) {
		settings.lock_after = atoi(afters[atoi(region + 11)].value);
		settings_changed();
	} else if (!strcmp(region, "clear:eyes")) {
		settings.eyes[0] = 0;
		settings_changed();
	} else if (!strcmp(region, "dnd")) {
		settings.dnd = !settings.dnd;
		settings_changed();
	} else if (!strcmp(region, "motion")) {
		settings.motion = !settings.motion;
		settings_changed();
	} else if (!strcmp(region, "wifi")) {
		if (status.has_wifi) {
			status_set_wifi(!status.wifi_on);
		}
	} else if (!colon) {
		set_slider(region, x);
	}
	for (size_t i = 0; colon && i < sizeof(choices) / sizeof(choices[0]); i++) {
		size_t n = strlen(choices[i].key);
		int k = atoi(colon + 1);
		if ((size_t)(colon - region) == n && !strncmp(region, choices[i].key, n) && k >= 0 && k < choices[i].n) {
			copy_str(choices[i].field, choices[i].size, choices[i].c[k].value);
			settings_changed();
		}
	}
	panel_redraw(p);
}

static void
drag(struct panel *p, const char *region, enum ui_phase phase, double x, double y, double dx, double dy)
{
	(void)y;
	(void)dx;
	if (phase == UI_BEGIN) { // what was needed to tell it from a click does not count (8.3)
		scroll0 = scroll + dy;
		nav0 = nav + dy;
	}
	if (!strcmp(region, "page")) {
		scroll_to(scroll0 - dy);
	} else if (!strcmp(region, "list")) {
		nav = nav0 - dy;
		panel_redraw(p);
	} else {
		set_slider(region, x);
	}
}

static void
changed(unsigned what)
{
	(void)what;
	has_pin = lock_has_pin();
	if (strcmp(chosen_scenery, settings.environment) != 0) { // also the first time
		copy_str(chosen_scenery, sizeof(chosen_scenery), settings.environment);
		nasked = 0;
		ask_spaced(NULL);
	}
	toplevel_title(T("Settings", "设置"));
	panel_redraw(&prefs);
}

static void
now_and_then(void *data)
{
	(void)data;
	look_again();
	if (status.preparing || !knows_worn) {
		ask_spaced(NULL); // it takes long: perhaps the headset has been taken off meanwhile, and no frames are made
	}
	panel_redraw(&prefs);
	ui_timer(30, now_and_then, NULL);
}

static struct panel prefs = {.id = "settings", .kind = "library", .w = 900, .h = 600, .draw = draw, .click = click, .drag = drag};

static void
start(void)
{
	page_begin();
	panel_add(&prefs);
	toast_instead = say;
	facts_begin();
	lock_look(); // from now on it says when the PIN comes or goes
	ui_timer(30, now_and_then, NULL);
	panel_show(&prefs, NULL);
	if (!toplevel_open(&prefs, "psl-settings", T("Settings", "设置"), 600, 320)) {
		ui_quit(1);
	}
	ui_timer(0, views_begin, NULL);
}

// A picture of the page at a group, and of what follows until the next one is on top.
static void
shots_of(const char *dir, const char *size, const char *id, const char *down)
{
	group_open(id);
	int i = place.group;
	for (int n = 1; place.group == i && n < 9; n++) {
		char suffix[64], number[8] = "";
		if (n > 1) {
			snprintf(number, sizeof(number), "-%d", n);
		}
		snprintf(suffix, sizeof(suffix), "%s-%s%s", size, id, number);
		ui_shot(&prefs, dir, suffix, NULL, n == 1 ? down : NULL);
		if (scroll >= scroll_end() - 0.5) {
			break;
		}
		scroll_to(scroll + prefs.h - TOP - 40);
	}
}

static void
shots(const char *dir)
{
	copy_str(facts.system, sizeof(facts.system), "PICO Space Linux");
	copy_str(facts.kernel, sizeof(facts.kernel), "Linux 6.12.58");
	copy_str(facts.host, sizeof(facts.host), "space");
	facts.logs = 48e6;
	copy_str(facts.addresses, sizeof(facts.addresses), "192.168.1.20");
	copy_str(facts.packages, sizeof(facts.packages), "psl-desktop 0.2.0-1\nsway 1:1.12-1\nmonado-pico 25.1.0-22\n");
	facts.root_used = 1.6e9;
	facts.root_size = 3.3e9;
	views_begin(NULL);
	copy_str(settings.environment, sizeof(settings.environment), "lake");
	copy_str(settings.picture, sizeof(settings.picture), "window");
	copy_str(settings.keyboard, sizeof(settings.keyboard), "auto");
	copy_str(settings.typing, sizeof(settings.typing), "auto");
	copy_str(settings.eyes, sizeof(settings.eyes), "-1.5,0,0,2,0,0");
	settings.motion = true;
	status.has_light = true;
	status.light = 0.7;
	has_pin = knows_worn = true;
	for (int i = 0; i < NGROUPS; i++) {
		shots_of(dir, "", groups[i].id, !strcmp(groups[i].id, "general") ? "language:1" : i == 0 ? "group:sound" : NULL);
	}
	// What the pages say in other cases
	struct status before = status;
	status.has_light = status.has_volume = false;
	settings.eyes[0] = 0;
	has_pin = knows_worn = false;
	facts.home_used = 9e9;
	facts.home_size = 9.5e9;
	facts.logs = 0;
	status.preparing = status.wifi_fixed = true;
	shots_of(dir, "-other", "network", "wifi");
	shots_of(dir, "-other", "interaction", "run:eyes");
	shots_of(dir, "-other", "windows", NULL);
	shots_of(dir, "-other", "sound", NULL);
	shots_of(dir, "-other", "lock", "run:pin set");
	shots_of(dir, "-other", "storage", NULL);
	copy_str(settings.environment, sizeof(settings.environment), "none");
	copy_str(status.surroundings, sizeof(status.surroundings), "cpu");
	status.has_wifi = false;
	copy_str(said, sizeof(said), T("This system does not let you switch Wi-Fi here", "系统不允许在这里开关 WLAN"));
	shots_of(dir, "-message", "network", NULL);
	shots_of(dir, "-message", "windows", "environment:clouds");
	said[0] = 0;
	status = before;
	facts.home_size = 0;
	copy_str(settings.environment, sizeof(settings.environment), "night");
	place.above = 1e6; // the page has just become shorter
	ui_shot(&prefs, dir, "-end", NULL, NULL);
	// Other sizes of the window
	static const struct
	{
		double w, h;
		const char *name;
	} others[] = {{1280, 800, "-large"}, {600, 640, "-small"}, {600, 320, "-small-low"}};
	has_pin = knows_worn = true;
	for (int k = 0; k < N(others); k++) {
		prefs.w = others[k].w;
		prefs.h = others[k].h;
		for (int i = 0; i < NGROUPS; i++) {
			if (k < 2 || !strcmp(groups[i].id, "network") || !strcmp(groups[i].id, "about")) {
				shots_of(dir, others[k].name, groups[i].id, NULL);
			}
		}
	}
	prefs.w = 900;
	prefs.h = 600;
	has_pin = knows_worn = false;
	group_open(groups[0].id);
}

const struct part part_prefs = {.name = "prefs", .start = start, .changed = changed, .shots = shots};
