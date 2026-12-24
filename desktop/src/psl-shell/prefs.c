// SPDX-License-Identifier: BSL-1.0
/*
 * prefs.c - the settings application (psl-shell --settings), 05-shell.md 9.9: one long page of groups in an ordinary
 * window (toplevel.c), with a list of the groups on the left. It runs beside the shell of the session, which keeps the
 * settings: what is changed here is told to it (settings.c), and what it writes is read again.
 */
#define _GNU_SOURCE
#include "shell.h"

#include "../psl-spaced/environment.h"

#include <arpa/inet.h>
#include <ifaddrs.h>
#include <math.h>
#include <net/if.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/utsname.h>
#include <sys/wait.h>
#include <unistd.h>

#define NAV_W 304.0       // with names
#define NAV_NARROW 80.0   // icons only
#define NARROW 960.0      // in a window that is not so wide
#define STACKED 560.0     // cards that are not so wide have the controls below the words
#define PAGE_TOP 28.0
#define PAGE_END 32.0
#define MESSAGE 56.0
#define GROUP_GAP 24.0
#define ROW 88.0          // a setting with a line about it
#define TALL 152.0        // the same with the control below
#define LINE 64.0         // a line of a list
#define CONTROL_W 296.0
#define CONTROL_H 56.0
#define CARD_R 24.0
#define SHOWN_APPS 32     // more never fit into one window
#define N(a) ((int)(sizeof(a) / sizeof((a)[0])))

static struct panel prefs;

static struct group
{
	const char *icon, *en, *zh;
	double y; // on the page, as it was drawn last
} groups[] = {
    {.icon = "settings", .en = "General", .zh = "通用"},
    {.icon = "pinch", .en = "Interaction", .zh = "交互"},
    {.icon = "windows", .en = "Windows and space", .zh = "窗口和空间"},
    {.icon = "bell", .en = "Notifications", .zh = "通知"},
    {.icon = "keyboard", .en = "Keyboard", .zh = "键盘"},
    {.icon = "wifi", .en = "Network", .zh = "网络"},
    {.icon = "volume", .en = "Sound and display", .zh = "声音和显示"},
    {.icon = "disk", .en = "Storage", .zh = "存储"},
    {.icon = "grid", .en = "Applications", .zh = "应用"},
    {.icon = "lock", .en = "Lock", .zh = "锁屏"},
    {.icon = "info", .en = "About", .zh = "关于"},
};
#define NGROUPS ((int)(sizeof(groups) / sizeof(groups[0])))

static double scroll, scroll0, page_h; // how far the page is moved up; when the drag began; its length
static double slider_x, slider_w;      // where the sliders are
static int chosen = -1;                // the group that was clicked, until the page is moved by hand
static char row_app[SHOWN_APPS][64];   // which application the switches with this number belong to
static int nrow_apps;

/*
 * Facts that are looked up when the window opens, and now and then.
 */

static struct
{
	char system[96], kernel[140], host[80], packages[256], logs[32];
	char addresses[256];
	double root_used, root_size, home_used, home_size; // bytes; size 0: not a disk of its own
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
	// "Archived and active journals take up 16.0M in the file system."
	const char *p = WIFEXITED(st) && WEXITSTATUS(st) == 0 ? strstr(out, "take up ") : NULL;
	if (p) {
		p += strlen("take up ");
		size_t n = strcspn(p, " ");
		snprintf(facts.logs, sizeof(facts.logs), "%.*s", n < sizeof(facts.logs) ? (int)n : 0, p);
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
	double x, w; // of the cards
	double y;    // where the next thing goes, in the window
	double end;  // nothing below this can be clicked
	int row;     // of the card
	bool stacked;
	double cx, cw; // of the controls
};

static bool
in_sight(const struct page *g, double y, double h)
{
	return y < g->p->h && y + h > 0;
}

// A region of the page. What is below its end or above the window is not there; too little of a control cannot be clicked.
static void
region(const struct page *g, const char *name, enum ui_kind kind, double x, double y, double w, double h)
{
	double y0 = fmax(y, 0), y1 = fmin(y + h, g->end);
	if (y1 - y0 >= 48) {
		ui_region(g->p, name, kind, x, y0, w, y1 - y0);
	}
}

static void
group_begin(struct page *g, int i)
{
	groups[i].y = g->y + scroll;
	if (in_sight(g, g->y, 36)) {
		ui_text(g->cr, T(groups[i].en, groups[i].zh), g->x + 24, g->y, g->w - 48, (struct ui_text){.size = 18, .weight = 700});
	}
	g->y += 36;
}

// n settings with a control of the full width, and other lines that are h high together
static void
card(struct page *g, int n, double h)
{
	h += n * (g->stacked ? TALL : ROW);
	g->row = 0;
	if (in_sight(g, g->y, h)) {
		ui_box(g->cr, g->x, g->y, g->w, h, CARD_R, UI_TILE, 0.6);
	}
}

static void
card_end(struct page *g)
{
	g->y += GROUP_GAP;
}

// One line of a card: a name, a few words about it (or NULL), and room of width right for the control. Returns the
// middle of the control, or NAN when the line cannot be seen.
static double
row(struct page *g, double h, const char *name, const char *words, double right)
{
	bool below = g->stacked && right == CONTROL_W;
	double y = g->y, tx = g->x + 24, tw = g->w - 48 - (right > 0 && !below ? right + 24 : 0);
	g->y += below ? TALL : h;
	if (!in_sight(g, y, g->y - y)) {
		return NAN;
	}
	if (g->row++ > 0) {
		cairo_rectangle(g->cr, tx, y, g->w - 48, 1);
		ui_color(g->cr, 0xFFFFFF, 0.14);
		cairo_fill(g->cr);
	}
	struct ui_text t1 = {.size = 16, .weight = 600}, t2 = {.size = 14, .weight = 400, .rgb = UI_TEXT2, .lines = 2};
	if (words && words[0]) {
		double h1 = ui_text_height(name, tw, t1), h2 = ui_text_height(words, tw, t2), top = y + (h - h1 - 2 - h2) / 2;
		ui_text(g->cr, name, tx, top, tw, t1);
		ui_text(g->cr, words, tx, top + h1 + 2, tw, t2);
	} else {
		ui_text_mid(g->cr, name, tx, y + h / 2, tw, t1);
	}
	return below ? y + TALL - 16 - CONTROL_H / 2 : y + h / 2;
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

static void
toggle(struct page *g, const char *name, double right, double cy, bool on, bool faint)
{
	if (isnan(cy)) {
		return;
	}
	double x = right - 72, y = cy - 20, a = faint ? 0.45 : 1;
	region(g, name, UI_BUTTON, x - 8, cy - 28, 88, 56);
	ui_box(g->cr, x, y, 72, 40, 20, on ? UI_ACCENT : ui_down(g->p, name) ? UI_TILE_HOT : UI_TILE, a);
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
	double x = g->cx, y = cy - CONTROL_H / 2, bar = CONTROL_H - 8;
	bool down = ui_down(g->p, name);
	region(g, name, UI_SLIDER, x, y, g->cw, CONTROL_H);
	ui_box(g->cr, x, y, g->cw, CONTROL_H, CONTROL_H / 2, down ? UI_TILE_HOT : UI_TILE, 1);
	ui_box(g->cr, x + 4, y + 4, bar + value * (g->cw - 8 - bar), bar, bar / 2, UI_ACCENT, 1);
	ui_icon(g->cr, icon, x + CONTROL_H / 2, cy, 24, UI_TEXT, 1);
	if (down) {
		ui_ring(g->cr, x, y, g->cw, CONTROL_H, CONTROL_H / 2);
	}
}

// A value that is only read.
static void
value(struct page *g, double cy, const char *text, double w)
{
	w = fmin(w, g->w * 0.5);
	if (!isnan(cy)) {
		ui_text_mid(g->cr, text, g->x + g->w - 24 - w, cy, w, (struct ui_text){.size = 14, .weight = 500, .rgb = UI_TEXT2, .align = UI_RIGHT, .lines = 2});
	}
}

static const struct choice languages[] = {{"auto", "System", "跟随系统"}, {"zh", "Chinese", "中文"}, {"en", "English", "英文"}};
static const struct choice pointings[] = {{"eyes", "Eyes", "眼睛"}, {"head", "Head", "头"}};
static const struct choice pinches[] = {{"light", "Light", "轻"}, {"standard", "Standard", "标准"}, {"firm", "Firm", "用力"}};
static const struct choice sizes[] = {{"large", "Large", "大"}, {"medium", "Medium", "中"}, {"small", "Small", "小"}};
static const struct choice pictures[] = {{"window", "Window", "当前窗口"}, {"view", "Whole view", "整个视野"}};
static const struct choice keyboards[] = {{"auto", "By itself", "自己出来"}, {"asked", "When called", "叫了才来"}};
static const struct choice typings[] = {{"auto", "Automatic", "跟随语言"}, {"zh", "Chinese", "中文"}, {"en", "English", "英文"}};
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

// Something that is done when it is clicked, and is no setting. Number k of n beside each other, each as wide as one of two.
static void
button(struct page *g, double cy, const char *region_name, const char *text, int k, int n)
{
	if (isnan(cy)) {
		return;
	}
	double w = (g->cw - 8) / 2, x = (g->stacked ? g->cx : g->cx + g->cw - n * (w + 8) + 8) + k * (w + 8), y = cy - CONTROL_H / 2;
	region(g, region_name, UI_BUTTON, x, y, w, CONTROL_H);
	ui_box(g->cr, x, y, w, CONTROL_H, CONTROL_H / 2, ui_down(g->p, region_name) ? UI_TILE_HOT : UI_TILE, 1);
	ui_text_mid(g->cr, text, x + 8, cy, w - 16, (struct ui_text){.size = 16, .weight = 600, .align = UI_CENTER});
}

static void
general(struct page *g)
{
	card(g, 3, 0);
	choice(g, row(g, ROW, T("Language", "语言"), T("Applications opened from the shell speak it too. Open ones do not change.", "从外壳打开的应用也用它，已经开着的不变。"), CONTROL_W),
	       "language", languages, N(languages), settings.language);
	button(g, row(g, ROW, T("Set up once more", "再走一遍首次设置"),
	              T("Language, how to wear it, the eyes, and two pages to practise on.", "语言，怎么戴，校准眼睛，还有两页练习。"), CONTROL_W),
	       "run:setup", T("Begin", "开始"), 0, 1);
	button(g, row(g, ROW, T("Lessons", "教程"),
	              T("Open, move and close a window, one step after the other. A minute or two.", "打开、移动、关掉窗口，一步一步来，一两分钟。"), CONTROL_W),
	       "run:lessons", T("Begin", "开始"), 0, 1);
	card_end(g);
}

static void
interaction(struct page *g)
{
	bool calibrated = settings.eyes[0];
	card(g, 3, 0);
	choice(g, row(g, ROW, T("Pointing", "指向方式"), T("What you look at, or where your head points. Without eye data it is the head.", "看着哪里，或者头朝着哪里。眼睛没有数据时临时用头。"), CONTROL_W),
	       "pointing", pointings, N(pointings), settings.pointing);
	choice(g, row(g, ROW, T("Pinch", "捏合力度"), T("How close the finger tips have to come: light 2.5 cm, standard 1.5 cm, firm 1 cm.", "两个指尖离多近算捏住：轻 2.5 厘米，标准 1.5 厘米，用力 1 厘米。"), CONTROL_W),
	       "pinch", pinches, N(pinches), settings.pinch);
	double cy = row(g, ROW, T("Calibration of the eyes", "校准眼睛"),
	                calibrated ? T("Calibrated. Once more, if what lights up is beside what you look at.", "校准过了。看着一处，亮的却是旁边时，再校准一次。")
	                           : T("Not calibrated. Do it if what lights up is beside what you look at.", "还没有校准。看着一处，亮的却是旁边时，校准一下。"),
	                CONTROL_W);
	if (calibrated) {
		button(g, cy, "run:eyes", T("Once more", "重新校准"), 0, 2);
		button(g, cy, "clear:eyes", T("Without it", "不用校准"), 1, 2);
	} else {
		button(g, cy, "run:eyes", T("Calibrate", "校准"), 0, 1);
	}
	card_end(g);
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
	while (c > 2 && (g->w - 48 + VIEW_GAP) / c - VIEW_GAP < 104) {
		c = (c + 1) / 2;
	}
	return c;
}

static double
view_width(const struct page *g)
{
	int c = view_columns(g);
	return (g->w - 48 - (c - 1) * VIEW_GAP) / c;
}

static double
views_height(const struct page *g)
{
	int c = view_columns(g), lines = (env_count() + c) / c;
	return lines * (view_width(g) * VIEW_PY / VIEW_PX + VIEW_NAME + VIEW_GAP) + 4;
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
	row(g, ROW, T("Scenery", "环境"), missing ? words : T("Your surroundings become a picture. The immersion says how far it opens.", "把四周换成一张图，张开多大看沉浸度。"), 0);
	int c = view_columns(g);
	double w = view_width(g), h = w * VIEW_PY / VIEW_PX + VIEW_NAME + VIEW_GAP;
	for (int k = 0; k <= env_count(); k++) {
		double y = g->y + k / c * h;
		if (in_sight(g, y - 6, h)) {
			view_card(g, k, g->x + 24 + k % c * (w + VIEW_GAP), y, w);
		}
	}
	g->y += views_height(g);
}

static void
windows_and_space(struct page *g)
{
	card(g, 3, ROW + views_height(g) + ROW);
	sceneries(g);
	slide(g, row(g, ROW, T("Immersion", "沉浸度"), T("How far the scenery opens, or how dark the room is. The crown changes it, too.", "环境张开多大；没有环境时，房间有多暗。也可以转旋钮。"), CONTROL_W), "immersion",
	      "immersion", settings.immersion);
	choice(g, row(g, ROW, T("Window size", "窗口大小"), T("All windows look larger or smaller. Applications keep their size in pixels.", "所有窗口一起变大变小，应用的像素尺寸不变。"), CONTROL_W),
	       "window_size", sizes, N(sizes), settings.window_size);
	choice(g, row(g, ROW, T("Snapshot", "截图"), T("Of the window in use, or of everything in view. The real room is not in the picture.", "截当前窗口，还是眼前的整个视野。真实的房间不会拍进去。"), CONTROL_W),
	       "picture", pictures, N(pictures), settings.picture);
	toggle(g, "motion", g->x + g->w - 24, row(g, ROW, T("Animations", "动画"), T("Windows and panels fade in and out and slide to their places.", "窗口和面板慢慢出现、消失，换地方时滑过去。"), 88), settings.motion,
	       false);
	card_end(g);
}

static void
notifications(struct page *g)
{
	card(g, 0, ROW);
	toggle(g, "dnd", g->x + g->w - 24, row(g, ROW, T("Do not disturb", "免打扰"), T("Notifications do not pop up, they wait in their panel. Urgent ones still pop up.", "通知不弹出来，只进通知面板。紧急的照样弹出。"), 88), settings.dnd,
	       false);
	card_end(g);
}

// Keys as they stand on a keyboard, from right to left.
static void
keys(struct page *g, double cy, const char *const caps[], int n)
{
	double right = g->x + g->w - 24;
	struct ui_text style = {.size = 14, .weight = 600, .align = UI_CENTER};
	for (int i = n - 1; !isnan(cy) && i >= 0; i--) {
		double w = fmax(40, ceil(ui_text_width(caps[i], style)) + 24);
		right -= w;
		ui_box(g->cr, right, cy - 18, w, 36, 10, UI_TILE, 1);
		ui_text_mid(g->cr, caps[i], right, cy, w, style);
		right -= 8;
	}
}

static void
keyboard(struct page *g)
{
	static const struct
	{
		const char *caps[3], *en, *zh;
	} shortcuts[] = {
	    {{"Super", "H"}, "Home", "主页"},
	    {{"Super", "C"}, "Control centre", "控制中心"},
	    {{"Super", "N"}, "Notifications", "通知"},
	    {{"Super", "Tab"}, "Tasks", "任务"},
	    {{"Super", "K"}, "On-screen keyboard", "屏幕键盘"},
	    {{"Super", "Space"}, "Type Chinese or English", "切换中英文"},
	    {{"Super", "↓"}, "Minimise the window", "窗口最小化"},
	    {{"Super", "W"}, "Close the window", "关闭窗口"},
	    {{"Super", "R"}, "Put the windows in front of you", "把窗口放回面前"},
	    {{"Super", "L"}, "See the room", "看房间"},
	    {{"Super", "Shift", "L"}, "Lock", "锁定"},
	    {{"Super", "S"}, "Spaces", "空间"},
	    {{"Super", "Ctrl", "← →"}, "Another space", "换空间"},
	    {{"Print"}, "Snapshot", "截图"},
	    {{"Shift", "Print"}, "Snapshot of the whole view", "截整个视野"},
	};
	card(g, 2, N(shortcuts) * LINE);
	choice(g, row(g, ROW, T("On-screen keyboard", "屏幕键盘"), T("In a text field it comes up by itself, unless a real keyboard is connected, or only when it is called.", "点进输入框时自己出来（接着真键盘时除外），或者只在叫它的时候出来。"), CONTROL_W),
	       "keyboard", keyboards, N(keyboards), settings.keyboard);
	choice(g, row(g, ROW, T("Typing", "打字"), T("Whether letters become Chinese. The key 中/英 and Super + Space change it, too.", "字母算拼音还是英文。按中/英键或者 Super + 空格也能换。"), CONTROL_W),
	       "typing", typings, N(typings), settings.typing);
	for (int i = 0; i < N(shortcuts); i++) {
		const char *caps[N(shortcuts[i].caps)];
		int n = 0;
		for (; n < N(caps) && shortcuts[i].caps[n]; n++) {
			caps[n] = !strcmp(shortcuts[i].caps[n], "Space") ? T("Space", "空格") : shortcuts[i].caps[n];
		}
		keys(g, row(g, LINE, T(shortcuts[i].en, shortcuts[i].zh), NULL, 200), caps, n);
	}
	card_end(g);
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
	card(g, 0, ROW + 2 * LINE);
	toggle(g, "wifi", g->x + g->w - 24, row(g, ROW, "Wi-Fi", state, 88), status.has_wifi && status.wifi_on, fixed);
	value(g, row(g, LINE, T("Address", "地址"), NULL, 400), facts.addresses[0] ? facts.addresses : T("None", "没有"), 400);
	value(g, row(g, LINE, T("Name of this device", "这台设备的名字"), NULL, 400), facts.host, 400);
	card_end(g);
}

static void
sound_and_display(struct page *g)
{
	const char *speaker = status.muted || status.volume <= 0 ? "volume-off" : status.volume < 0.5 ? "volume-low" : "volume";
	card(g, status.has_volume + status.has_light, (!status.has_volume + !status.has_light) * ROW);
	double cy = row(g, ROW, T("Volume", "音量"), status.has_volume ? NULL : T("There is no sound device", "没有声音设备"), status.has_volume ? CONTROL_W : 0);
	if (status.has_volume) {
		slide(g, cy, "volume", speaker, status.muted ? 0 : status.volume);
	}
	cy = row(g, ROW, T("Brightness", "亮度"), status.has_light ? NULL : T("The brightness of this display cannot be changed here", "这块屏幕的亮度不能在这里调"), status.has_light ? CONTROL_W : 0);
	if (status.has_light) {
		slide(g, cy, "light", "sun", status.light);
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
	double cy = row(g, ROW, name, words, CONTROL_W);
	if (!isnan(cy)) {
		double part = size > 0 ? used / size : 0;
		ui_box(g->cr, g->cx, cy - 6, g->cw, 12, 6, UI_TILE, 1);
		ui_box(g->cr, g->cx, cy - 6, fmax(12, part * g->cw), 12, 6, part > 0.9 ? UI_DANGER : UI_ACCENT, 1);
	}
}

static void
storage(struct page *g)
{
	card(g, facts.home_size > 0 ? 2 : 1, facts.logs[0] ? LINE : 0);
	disk_row(g, T("System", "系统"), facts.root_used, facts.root_size);
	if (facts.home_size > 0) {
		disk_row(g, T("Personal files", "个人文件"), facts.home_used, facts.home_size);
	}
	if (facts.logs[0]) {
		value(g, row(g, LINE, T("Logs", "日志"), NULL, 200), facts.logs, 200);
	}
	card_end(g);
}

static bool
listed(const struct app *a)
{
	return !list_has(settings.hide, a->id);
}

static void
applications(struct page *g)
{
	int n = 0;
	for (int i = 0; i < napps; i++) {
		n += listed(&apps[i]);
	}
	// No room for the size: the two switches only
	double right = g->x + g->w - 24, size_w = g->stacked ? 0 : 96, dock = right - (size_w > 0 ? size_w + 24 : 0), home = dock - (g->stacked ? 88 : 104);
	if (in_sight(g, g->y - 36, 36)) { // beside the name of the group
		struct ui_text t = {.size = 14, .weight = 500, .rgb = UI_TEXT2, .align = UI_CENTER};
		ui_text_mid(g->cr, T("Library", "主页"), home - 80, g->y - 24, 88, t);
		ui_text_mid(g->cr, T("Dock", "程序坞"), dock - 80, g->y - 24, 88, t);
		if (size_w > 0) {
			ui_text_mid(g->cr, T("Last size", "上次的大小"), right - size_w, g->y - 24, size_w, t);
		}
	}
	card(g, 0, fmax(n, 1) * LINE);
	nrow_apps = 0;
	for (int i = 0; i < napps; i++) {
		struct app *a = &apps[i];
		if (!listed(a)) {
			continue;
		}
		double cy = row(g, LINE, "", NULL, 0);
		if (isnan(cy) || nrow_apps >= SHOWN_APPS) {
			continue;
		}
		int k = nrow_apps++;
		char name[32], size[32];
		copy_str(row_app[k], sizeof(row_app[k]), a->id);
		ui_app_icon(g->cr, a->icon, a->name, g->x + 44, cy, 40);
		ui_text_mid(g->cr, a->name, g->x + 78, cy, home - 88 - g->x - 78, (struct ui_text){.size = 16, .weight = 600});
		snprintf(name, sizeof(name), "library:%d", k);
		toggle(g, name, home, cy, !a->hidden, false);
		snprintf(name, sizeof(name), "dock:%d", k);
		toggle(g, name, dock, cy, app_pinned(a), false);
		if (size_w > 0) {
			snprintf(size, sizeof(size), "%d×%d", a->w, a->h);
			value(g, cy, size, size_w);
		}
	}
	if (!n) {
		row(g, LINE, T("There are no applications", "没有应用"), NULL, 0);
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
	card(g, 2, 0);
	double cy = row(g, ROW, T("PIN", "锁屏密码"),
	                has_pin ? T("Four digits. They are asked for at start-up and whenever the headset is locked.", "四位数字，开机时、锁了以后都要输。")
	                        : T("There is none yet: whoever puts the headset on can use everything in it.", "还没有设，谁戴上头显都能用里面的东西。"),
	                CONTROL_W);
	if (has_pin) {
		button(g, cy, "run:pin set", T("Change", "更改"), 0, 2);
		button(g, cy, "run:pin remove", T("Remove", "去掉"), 1, 2);
	} else {
		button(g, cy, "run:pin set", T("Set", "设置"), 0, 1);
	}
	cy = row(g, ROW, T("Lock after taking it off", "摘下多久以后锁"),
	         knows_worn ? T("If you put it on again before that, no PIN is needed.", "在这以前戴回来，不用输密码。")
	                    : T("This device does not say yet whether it is worn.", "这台设备还不会说有没有戴着。"),
	         CONTROL_W);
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
	card(g, 0, (2 + N(parts)) * LINE + ROW);
	value(g, row(g, LINE, T("System", "系统"), NULL, 400), facts.system, 400);
	value(g, row(g, LINE, T("Kernel", "内核"), NULL, 400), facts.kernel, 400);
	for (int i = 0; i < N(parts); i++) {
		package_version(parts[i].package, version, sizeof(version));
		value(g, row(g, LINE, T(parts[i].en, parts[i].zh), NULL, 200), version[0] ? version : "–", 200);
	}
	row(g, ROW, T("Licences", "许可"), T("The shell is free software under the Boost Software License 1.0. The licences of all packages are in /usr/share/licenses.",
	    "外壳是自由软件，用 Boost 软件许可 1.0。每个软件包的许可在 /usr/share/licenses。"), 0);
	card_end(g);
}

static void (*const contents[])(struct page *g) = {general, interaction, windows_and_space, notifications, keyboard, network, sound_and_display, storage, applications, lock, about};
_Static_assert(sizeof(contents) / sizeof(contents[0]) == sizeof(groups) / sizeof(groups[0]), "every group has its contents");

static double
margin(const struct panel *p) // on both sides of the cards
{
	return p->w < NARROW ? 24 : 32;
}

static double
scroll_end(void)
{
	return fmax(0, page_h - prefs.h);
}

static int
group_now(void)
{
	if (chosen >= 0) {
		return chosen;
	}
	int at = 0;
	for (int i = 0; i < NGROUPS; i++) {
		at = groups[i].y - scroll <= PAGE_TOP + 40 ? i : at;
	}
	return scroll > 0 && scroll >= scroll_end() - 0.5 ? NGROUPS - 1 : at;
}

static void
navigation(struct panel *p, cairo_t *cr, double w)
{
	bool narrow = w < NAV_W;
	double top = narrow ? 20 : 88, each = narrow ? 52 : 60;
	// In a low window they move together, and when that is not enough, the list goes along with the page.
	each = fmin(each, fmax(48, (p->h - top - 12) / NGROUPS));
	int now = group_now();
	double end = top + NGROUPS * each + 12;
	top -= fmax(0, fmin(end - p->h, top + (now + 0.5) * each - p->h / 2));
	if (!narrow) {
		ui_text_mid(cr, T("Settings", "设置"), 32, top - 40, w - 64, (struct ui_text){.size = 26, .weight = 700});
	}
	for (int i = 0; i < NGROUPS; i++) {
		char name[32];
		double y = top + i * each, h = fmin(56, each), x = narrow ? 12 : 16, iw = w - 2 * x;
		snprintf(name, sizeof(name), "group:%d", i);
		region(&(struct page){.p = p, .end = p->h}, name, UI_BUTTON, x, y, iw, h);
		if (i == now || ui_down(p, name)) {
			ui_box(cr, x, y, iw, h, 16, i == now ? UI_TILE : UI_TILE_HOT, 1);
		}
		ui_icon(cr, groups[i].icon, narrow ? w / 2 : x + 28, y + h / 2, 24, UI_TEXT, 1);
		if (!narrow) {
			ui_text_mid(cr, T(groups[i].en, groups[i].zh), x + 54, y + h / 2, iw - 66, (struct ui_text){.size = 16, .weight = i == now ? 600 : 500});
		}
	}
	cairo_rectangle(cr, w, 0, 1, p->h);
	ui_color(cr, 0xFFFFFF, 0.14);
	cairo_fill(cr);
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
	ui_color(cr, UI_PLATE, 1);
	cairo_paint(cr);
	double nav = p->w < NARROW ? NAV_NARROW : NAV_W;
	struct page g = {.p = p, .cr = cr, .x = nav + margin(p), .end = settings_failed() || said[0] ? message_top(p) : p->h};
	g.w = p->w - g.x - margin(p);
	g.stacked = g.w < STACKED;
	g.cw = slider_w = fmin(CONTROL_W, g.w - 48);
	g.cx = slider_x = g.stacked ? g.x + 24 : g.x + g.w - 24 - g.cw;
	for (int round = 0; round < 2; round++) {
		ui_regions_clear(p);
		ui_region(p, "page", UI_SCROLL, nav + 1, 0, p->w - nav - 1, p->h);
		g.y = PAGE_TOP - scroll;
		for (int i = 0; i < NGROUPS; i++) {
			group_begin(&g, i);
			contents[i](&g);
		}
		page_h = g.y - GROUP_GAP + PAGE_END + scroll + (settings_failed() ? MESSAGE : 0); // the line covers the end of the page
		if (scroll <= scroll_end()) {
			break;
		}
		// The page has become shorter, or the window higher: once more from there.
		scroll = scroll_end();
		ui_color(cr, UI_PLATE, 1);
		cairo_paint(cr);
	}
	navigation(p, cr, nav);
	message(&g);
}

static void
scroll_to(double y)
{
	scroll = fmax(0, fmin(scroll_end(), y));
	panel_redraw(&prefs);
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
		chosen = atoi(region + 6);
		scroll_to(groups[chosen < NGROUPS ? chosen : 0].y - PAGE_TOP);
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
	(void)p;
	(void)y;
	(void)dx;
	if (strcmp(region, "page") != 0) {
		set_slider(region, x);
		return;
	}
	if (phase == UI_BEGIN) {
		scroll0 = scroll;
		chosen = -1;
	}
	scroll_to(scroll0 - dy);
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

static struct panel prefs = {.id = "settings", .kind = "library", .w = 1280, .h = 800, .draw = draw, .click = click, .drag = drag};

static void
start(void)
{
	panel_add(&prefs);
	toast_instead = say;
	facts_begin();
	lock_look(); // from now on it says when the PIN comes or goes
	ui_timer(30, now_and_then, NULL);
	panel_show(&prefs, NULL);
	if (!toplevel_open(&prefs, "psl-settings", T("Settings", "设置"), 480, 320)) {
		ui_quit(1);
	}
	ui_timer(0, views_begin, NULL);
}

// The page is higher than a window: one picture for every part of it.
static void
shots(const char *dir)
{
	copy_str(facts.system, sizeof(facts.system), "PICO Space Linux");
	copy_str(facts.kernel, sizeof(facts.kernel), "Linux 6.12.58");
	copy_str(facts.host, sizeof(facts.host), "space");
	copy_str(facts.logs, sizeof(facts.logs), "16.0M");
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
	scroll = 0;
	for (int i = 0; i < 16; i++) {
		char suffix[16];
		snprintf(suffix, sizeof(suffix), "-%d", i + 1);
		ui_shot(&prefs, dir, suffix, NULL, i == 0 ? "language:1" : NULL);
		if (scroll >= scroll_end() - 0.5) {
			break;
		}
		scroll = fmin(scroll + prefs.h - 40, scroll_end());
	}
	settings.eyes[0] = 0;
	scroll = 0;
	ui_shot(&prefs, dir, "-not-calibrated", NULL, "run:eyes");
	struct status before = status;
	status.preparing = status.has_wifi = status.wifi_fixed = true;
	copy_str(said, sizeof(said), T("This system does not let you switch Wi-Fi here", "系统不允许在这里开关 Wi-Fi"));
	scroll = groups[2].y - PAGE_TOP;
	ui_shot(&prefs, dir, "-preparing", NULL, NULL);
	scroll = groups[5].y - PAGE_TOP;
	ui_shot(&prefs, dir, "-wifi", NULL, NULL);
	prefs.w = 480;
	prefs.h = 560;
	ui_shot(&prefs, dir, "-small-wifi", "group:10", NULL); // beside the message
	prefs.w = 1280;
	prefs.h = 800;
	status = before;
	said[0] = 0;
	scroll = scroll_end() + 100; // the page has just become shorter
	ui_shot(&prefs, dir, "-end", NULL, NULL);
	copy_str(settings.environment, sizeof(settings.environment), "none");
	copy_str(status.surroundings, sizeof(status.surroundings), "cpu");
	scroll = groups[2].y - PAGE_TOP;
	ui_shot(&prefs, dir, "-no-scenery", NULL, "environment:clouds");
	status.surroundings[0] = 0;
	prefs.w = 768;
	prefs.h = 520;
	scroll = groups[2].y - PAGE_TOP;
	ui_shot(&prefs, dir, "-narrow-space", NULL, NULL);
	chosen = 8;
	scroll = 0;
	ui_shot(&prefs, dir, "-narrow", NULL, NULL);
	scroll = groups[8].y - PAGE_TOP;
	ui_shot(&prefs, dir, "-narrow-apps", NULL, NULL);
	prefs.w = 480;
	prefs.h = 640;
	chosen = -1;
	scroll = 0;
	ui_shot(&prefs, dir, "-small-1", NULL, NULL);
	scroll = groups[2].y - PAGE_TOP;
	ui_shot(&prefs, dir, "-small-space", NULL, NULL);
	scroll = groups[7].y - PAGE_TOP;
	ui_shot(&prefs, dir, "-small-2", NULL, NULL);
	has_pin = knows_worn = true;
	scroll = groups[9].y - PAGE_TOP;
	ui_shot(&prefs, dir, "-small-lock", NULL, NULL);
	prefs.h = 320;
	scroll = groups[5].y - PAGE_TOP;
	ui_shot(&prefs, dir, "-small-3", NULL, NULL);
	prefs.w = 1280;
	prefs.h = 800;
	chosen = 9;
	scroll = groups[9].y - PAGE_TOP;
	ui_shot(&prefs, dir, "-lock", NULL, "run:pin remove");
	has_pin = knows_worn = false;
	chosen = -1;
	scroll = 0;
}

const struct part part_prefs = {.name = "prefs", .start = start, .changed = changed, .shots = shots};
