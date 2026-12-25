// SPDX-License-Identifier: BSL-1.0
/*
 * setup.c - the first use, the calibration of the eyes, and the card that offers it (desktop/docs/05-shell.md 4.6, 6.10, 9.13).
 *
 * One panel shows one page after the other. Until the eyes are calibrated the head points, because eyes that are off by a few
 * degrees would click the button beside the one that is meant. Who cannot point at all uses the crown: one button at a time has
 * the blue edge, turning goes to the next one, pressing clicks it.
 */
#define _GNU_SOURCE
#include "../shell-proto/shell_proto.h"
#include "shell.h"

#include <math.h>
#include <stdio.h>
#include <string.h>

enum page
{
	P_NONE, // the panel is not there
	P_LANGUAGE,
	P_WEAR,
	P_EYES, // from here to P_BAD: the calibration. Says what comes
	P_DOTS,
	P_GOOD, // they are calibrated
	P_BAD,  // they are not
	P_PINCH,
	P_SCROLL,
	P_NETWORK,
	P_END,
};
static enum page page;
static bool desktop;    // opened from there: it can be cancelled, and has changed nothing then
static bool only_eyes;  // only the calibration
static bool calibrated; // since it was opened: from then on the eyes point
static struct
{
	char language[8], pointing[8], eyes[96];
} before; // what a cancelled one goes back to

static bool seen; // the eyes have had data in this session
static bool lost; // they have none now, and the head points for them (4.6)

static struct panel panel;
static char chosen[32]; // the button with the blue edge
static bool inherited;  // it has it only because the pointer was on it when the page came up

/*
 * What did not work with a point.
 */

enum why
{
	W_NONE,
	W_LOST,
	W_HEAD,
	W_MOVING,
	W_FAR,
	W_FIT, // the point does not go with the others, or they do not go together
};
static const struct
{
	const char *name;    // at psl-spaced
	const char *en, *zh; // at the dot
	const char *page_en, *page_zh;
} whys[] = {
    [W_LOST] = {"lost", "Your eyes could not be seen. Once more", "没看到你的眼睛，再来一次", "Your eyes could not be seen.",
                "刚才看不到你的眼睛。"},
    [W_HEAD] = {"head", "Your head moved. Once more", "头动了，再来一次", "Your head kept moving.", "你的头一直在动。"},
    [W_MOVING] = {"moving", "Rest your eyes on the white point", "眼睛没停住，盯着白点再捏一次", "Your eyes did not rest on the dot.",
                  "眼睛没有停在圆点上。"},
    [W_FAR] = {"far", "You looked somewhere else. Once more", "看的不是圆点，再来一次", "Your eyes were not on the dot.", "眼睛看的不是圆点。"},
    [W_FIT] = {"", "This one does not fit the others. Once more", "这个点和别的对不上，再来一次", "The five dots do not go together.",
               "五个点量出来对不上。"},
};
static enum why why;

/*
 * The pages.
 */

// The setting says that the eyes point, and there are data from them (as if there were in a picture that --shots makes).
// Otherwise texts speak of the dot of the head.
bool
setup_eyes_point(void)
{
	return !strcmp(settings.pointing, "eyes") && (seen || ui_offline) && !lost;
}

static bool
eyes_now(void)
{
	return calibrated && setup_eyes_point();
}

static bool
needs_network(void)
{
	return status.has_wifi && !status.has_network;
}

// The page that "back" goes to. P_NONE: this one is the first, or it has no such button.
static enum page
page_before(void)
{
	switch (page) {
	case P_WEAR: return P_LANGUAGE;
	case P_EYES: return only_eyes ? P_NONE : P_WEAR;
	case P_GOOD: return P_EYES;
	case P_BAD: return why != W_LOST ? P_EYES : only_eyes ? P_NONE : P_WEAR; // without data P_EYES would be this one again
	case P_PINCH: return eyes_now() ? P_GOOD : P_EYES;
	case P_SCROLL: return P_PINCH;
	case P_NETWORK: return P_SCROLL;
	case P_END: return needs_network() ? P_NETWORK : P_SCROLL;
	default: return P_NONE;
	}
}

static bool all_read; // the practice text has been pulled to its end

struct words
{
	const char *title, *text;
	const char *go, *other; // the main button and the second one, or NULL
};

static struct words
words(void)
{
	static char text[256];
	const char *head = T("Use my head", "先用头指"), *again = T("Try again", "再试一次"), *skip = T("Skip", "跳过");
	bool blind = why == W_LOST;
	switch (page) {
	case P_LANGUAGE:
		return (struct words){.title = T("Hello", "你好"), .text = "选择语言 · Choose your language"};
	case P_WEAR:
		return (struct words){T("Adjust the headset", "把头显戴好"),
		                      T("Move it until this text is at its sharpest.\nThen tighten the band, so that it stays there.",
		                        "上下左右挪一挪，直到这几行字最清楚。\n再把头带收紧，让它不往下滑。"),
		                      T("It is sharp", "看清楚了"), NULL};
	case P_EYES:
		return (struct words){T("Calibrate the eyes", "校准眼睛"),
		                      T("Five dots come up, one after the other.\nKeep your head still, look at the dot, and pinch.",
		                        "会出来五个圆点，一次一个。\n头别动，眼睛看着中间的白点，捏一下手指。"),
		                      T("Start", "开始"), calibrated ? T("Keep what I have", "不用再量") : head};
	case P_GOOD:
		return (struct words){T("Calibrated", "校准好了"),
		                      T("From now on you point with your eyes.\nWhat you look at lights up, and a pinch clicks it.",
		                        "现在用眼睛指。\n看着哪里，哪里就变亮，捏一下就点到它。"),
		                      only_eyes ? T("Done", "完成") : T("Next", "下一步"), T("Once more", "再来一次")};
	case P_BAD:
		snprintf(text, sizeof(text), "%s\n%s", T(whys[why].page_en, whys[why].page_zh),
		         T("You can use your head for now,\nand calibrate later in the settings.", "可以先用头指，以后在设置里再校准。"));
		return (struct words){T("That did not work", "没有校准好"), text, blind ? head : again, blind ? again : head};
	case P_PINCH:
		return (struct words){T("Practise pinching", "练习捏合"),
		                      eyes_now() ? T("Look at the circle that is lit, and pinch.", "看着亮的圆圈，捏一下。")
		                                 : T("Put the dot on the circle that is lit, and pinch.", "把圆点对准亮的圆圈，捏一下。"),
		                      NULL, skip};
	case P_SCROLL:
		return (struct words){T("Practise scrolling", "练习滚动"),
		                      T("Hold the text with a pinch and pull it up, to its end.", "捏住这段字往上拉，看到最后。"),
		                      all_read ? T("Next", "下一步") : NULL, all_read ? NULL : skip};
	case P_NETWORK:
		return (struct words){T("No network yet", "还没有连上网络"),
		                      T("Wi-Fi cannot be chosen in here yet.\nSet it up from a computer, over the cable.\nThat can wait.",
		                        "现在还不能在这里选 WLAN。\n用数据线接上电脑，从电脑上设置，改天再弄也行。"),
		                      T("Later", "以后再说"), NULL};
	case P_END:
		return (struct words){T("That is all", "好了"),
		                      T("Learn a few moves? It takes two or three minutes.\nYou can do it later from the control centre.",
		                        "要不要学几个动作？两三分钟就够。\n以后在控制中心里也能学。"),
		                      T("To the desktop", "进入桌面"), T("Show me", "学几个动作")};
	default:
		return (struct words){.title = "", .text = ""};
	}
}

// Every button of the page, the main one first: the crown goes round in this order.
static int
targets(const char *out[4])
{
	int n = 0;
	struct words w = words();
	if (page == P_LANGUAGE) {
		out[n++] = ui_chinese() ? "zh" : "en";
		out[n++] = ui_chinese() ? "en" : "zh";
	} else if (page == P_PINCH) {
		out[n++] = "ring";
	}
	if (w.go) {
		out[n++] = "go";
	}
	if (w.other) {
		out[n++] = "other";
	}
	if (page_before() != P_NONE) {
		out[n++] = "back";
	} else if (desktop && page != P_DOTS) {
		out[n++] = "cancel";
	}
	return n;
}

static int
target(const char *region) // its place in the order, or -1
{
	const char *all[4];
	int n = targets(all);
	while (--n >= 0 && strcmp(all[n], region) != 0) {
	}
	return n;
}

static void
choose(const char *region)
{
	panel_redraw_region(&panel, chosen);
	copy_str(chosen, sizeof(chosen), region);
	panel_redraw_region(&panel, chosen);
	inherited = false;
}

// The blue edge goes to the main button, unless something else is pointed at: a pinch would click that.
static void
choose_main(void)
{
	const char *all[4];
	int n = targets(all);
	bool points = target(panel.hot) >= 0;
	choose(points ? panel.hot : n > 0 ? all[0] : "");
	inherited = points;
}

/*
 * The five points (4.6).
 */

#define PAGE_W 640.0
#define PAGE_H 420.0
#define DOTS_W 760.0
#define DOTS_H 560.0
#define DOTS 5
#define DOT_D 96.0
#define TRIES 3
static const struct
{
	double x, y;
} dots[DOTS] = {{380, 280}, {95, 92}, {665, 92}, {665, 468}, {95, 468}};
static int dot;            // the one that is there
static bool taken[DOTS];   // measured
static int tries[DOTS];    // how often it did not work. It counts on when the point has been measured in between
static int look_timer;

static void
say(const char *what)
{
	struct sm_out *m = ui_msg("eyes");
	sm_str(m, "do", what);
	ui_send(m);
}

static void
look(void *data)
{
	(void)data;
	look_timer = 0;
	if (page != P_DOTS || !panel.on) {
		return; // shown() asks for it
	}
	struct sm_out *m = ui_msg("eyes");
	sm_str(m, "do", "look");
	sm_int(m, "n", dot);
	sm_str(m, "id", panel.id);
	sm_num(m, "x", dots[dot].x);
	sm_num(m, "y", dots[dot].y);
	ui_send(m);
}

// psl-spaced is asked to measure after the point has been drawn: this runs when the loop comes round.
static void
look_soon(void)
{
	ui_timer_stop(&look_timer);
	look_timer = ui_timer(0, look, NULL);
}

/*
 * From page to page.
 */

#define RINGS 3
static int ring;      // how many circles have been pinched
static double scroll; // of the practice text, from its top

static void
open_page(enum page to)
{
	if (lost && (to == P_DOTS || (to == P_EYES && !calibrated))) {
		to = P_BAD;
		why = W_LOST;
	}
	if (page == P_DOTS) {
		say("stop");
	}
	panel_press_over(&panel); // the buttons of all pages have the same names
	page = to;
	ring = 0;
	scroll = 0;
	all_read = false;
	bool measures = page == P_DOTS;
	panel_size(&panel, measures ? DOTS_W : PAGE_W, measures ? DOTS_H : PAGE_H);
	choose_main();
	panel_redraw(&panel);
	if (measures) {
		dot = 0;
		memset(taken, 0, sizeof(taken));
		memset(tries, 0, sizeof(tries));
		why = W_NONE;
		look_soon();
	}
}

static void
fail(enum why because)
{
	why = because;
	open_page(P_BAD);
}

static void
not_taken(int which, enum why because)
{
	if (++tries[which] >= TRIES) {
		fail(because);
		return;
	}
	why = because;
	panel_redraw(&panel);
}

static void
dot_taken(void)
{
	taken[dot] = true;
	why = W_NONE;
	for (int i = 0; i < DOTS; i++) {
		if (!taken[i]) {
			dot = i;
			panel_redraw(&panel);
			look_soon();
			return;
		}
	}
	say("fit"); // the last one stays until the answer is there
}

static void
remember(void)
{
	copy_str(before.language, sizeof(before.language), settings.language);
	copy_str(before.pointing, sizeof(before.pointing), settings.pointing);
	copy_str(before.eyes, sizeof(before.eyes), settings.eyes);
}

static void
fitted(const char *six)
{
	copy_str(settings.eyes, sizeof(settings.eyes), six);
	copy_str(settings.pointing, sizeof(settings.pointing), "eyes");
	calibrated = true;
	if (only_eyes) {
		remember(); // that was all of it: what the page says is so, also when it is locked now
	}
	settings_with_head(false);
	settings_changed();
	open_page(P_GOOD);
}

static void
finish(bool lessons)
{
	bool all = !only_eyes;
	desktop = false; // what has changed stays
	if (all) {
		settings.setup = false;
		settings_changed();
		settings_flush();
	}
	mode_ask(MODE_OPEN);
	if (lessons) {
		lessons_begin();
	} else if (all) {
		shell_open("library", NULL);
	}
}

static void
after_eyes(void)
{
	if (only_eyes) {
		finish(false);
	} else {
		open_page(P_PINCH);
	}
}

static void
use_head(void)
{
	copy_str(settings.pointing, sizeof(settings.pointing), "head");
	settings_changed();
}

static void
without_eyes(void)
{
	use_head();
	after_eyes();
}

static void
try_again(void)
{
	if (lost) {
		toast_icon("eye", T("Your eyes still cannot be seen", "还是看不到你的眼睛"));
	} else {
		open_page(P_DOTS);
	}
}

static void
clicked_go(void)
{
	switch (page) {
	case P_WEAR: open_page(P_EYES); break;
	case P_EYES: open_page(P_DOTS); break;
	case P_GOOD: after_eyes(); break;
	case P_BAD: why == W_LOST ? without_eyes() : try_again(); break;
	case P_SCROLL: open_page(needs_network() ? P_NETWORK : P_END); break;
	case P_NETWORK: open_page(P_END); break;
	case P_END: finish(false); break;
	default: break;
	}
}

static void
clicked_other(void)
{
	switch (page) {
	case P_EYES: calibrated ? after_eyes() : without_eyes(); break;
	case P_GOOD: open_page(P_DOTS); break;
	case P_BAD: why == W_LOST ? try_again() : without_eyes(); break;
	case P_PINCH: open_page(P_SCROLL); break;
	case P_SCROLL: clicked_go(); break;
	case P_END: finish(true); break;
	default: break;
	}
}

static void
clicked(const char *region)
{
	if (target(region) < 0) {
		return; // beside the buttons, or a button of the page before
	}
	if (!strcmp(region, "zh") || !strcmp(region, "en")) {
		copy_str(settings.language, sizeof(settings.language), region);
		settings_changed();
		open_page(P_WEAR);
	} else if (!strcmp(region, "back")) {
		open_page(page_before());
	} else if (!strcmp(region, "cancel")) {
		mode_ask(MODE_OPEN);
	} else if (!strcmp(region, "go")) {
		clicked_go();
	} else if (!strcmp(region, "other")) {
		clicked_other();
	} else if (++ring < RINGS) {
		panel_redraw(&panel);
	} else {
		open_page(P_SCROLL);
	}
}

/*
 * What it looks like.
 */

#define BUTTON_W 240.0
#define BUTTON_H 80.0
#define BUTTON_Y 268.0
#define LEFT_X 68.0 // of two buttons
#define RIGHT_X 332.0
#define HEAD_Y 52.0 // the middle of the title, and of the button that goes back
#define TEXT_Y 98.0
#define TEXT_MID 172.0 // the middle of a text that is alone between the title and the buttons
#define SIDE 48.0
#define VIEW_X 48.0 // the practice text and its ground
#define VIEW_Y 134.0
#define VIEW_H 122.0
#define VIEW_PAD 14.0

static const struct ui_text title_style = {.size = 40, .weight = 700, .align = UI_CENTER};
static const struct ui_text text_style = {.size = 22, .weight = 400, .rgb = UI_TEXT2, .align = UI_CENTER, .lines = 5};
static const struct ui_text small_style = {.size = 14, .weight = 400, .rgb = UI_TEXT2, .align = UI_CENTER};
static const struct ui_text read_style = {.size = 18, .weight = 400, .lines = 99};

static const char *
practice(void)
{
	return T("Let your hand rest in front of you, there is no need to hold it up. Touch the thumb with the forefinger and let "
	         "go: that is a pinch. Do not let go, and you hold what you pinched.\n\n"
	         "What you hold goes where your hand goes. Like this text: your hand goes up, and it goes up, too.\n\n"
	         "There is a crown on the right of the headset. Press it, and the home page comes up; press it again, and it goes "
	         "away. Hold it for a moment, and all windows come back in front of you. Turn it, and the room around you gets "
	         "darker, or becomes the scenery you have chosen.\n\n"
	         "Press the function key once for the control centre: volume, pictures, the keyboard. Press it four times to point "
	         "with the head instead of the eyes, or the other way round.\n\n"
	         "You have come to the end. That was scrolling.",
	         "手放松，放在身前就行，不用举高。拇指和食指碰一下再松开，就是捏一下。碰着不松开，就是捏住。\n\n"
	         "捏住以后，手往哪里动，东西就往哪里动。像现在这样，手往上，字也往上。\n\n"
	         "头显右边有一个旋钮。按一下，主页出来，再按一下就收起。按住一会儿，窗口都回到面前。转一转，四周会慢慢暗下来，"
	         "或者变成你选的风景。\n\n"
	         "功能键按一下，控制中心出来，声音、截屏、键盘都在那里。按四下，在用眼睛指和用头指之间换。\n\n"
	         "看到这里，滚动就学会了。");
}

static double
text_w(void)
{
	return PAGE_W - 2 * (VIEW_X + VIEW_PAD) - 8; // the bar beside it
}

static double
scroll_max(void)
{
	return fmax(ui_text_height(practice(), text_w(), read_style) + 2 * VIEW_PAD - VIEW_H, 0);
}

// The ground of a button. What stands on it is drawn after this, then cairo_restore(). It does not light up by itself: the blue
// edge is in one place only, and goes to what is pointed at.
static void
ground(struct panel *p, cairo_t *cr, const char *region, double x, double y, double w, double h, bool main)
{
	double s = ui_down(p, region) ? 0.95 : 1, cx = x + w / 2, cy = y + h / 2;
	bool edge = !strcmp(chosen, region);
	ui_region(p, region, UI_BUTTON, x, y, w, h);
	cairo_save(cr);
	cairo_translate(cr, cx, cy);
	cairo_scale(cr, s, s);
	cairo_translate(cr, -cx, -cy);
	ui_box(cr, x, y, w, h, h / 2, main ? UI_ACCENT : edge ? UI_TILE_HOT : UI_TILE, 1);
	if (edge) {
		ui_ring(cr, x, y, w, h, h / 2);
	}
}

static void
button(struct panel *p, cairo_t *cr, const char *region, const char *text, double x, bool main)
{
	struct ui_text st = {.size = 22, .weight = 600, .align = UI_CENTER, .lines = 2};
	ground(p, cr, region, x, BUTTON_Y, BUTTON_W, BUTTON_H, main);
	ui_text_mid(cr, text, x + 20, BUTTON_Y + BUTTON_H / 2, BUTTON_W - 40, st);
	cairo_restore(cr);
}

static void
draw_top(struct panel *p, cairo_t *cr)
{
	bool back = page_before() != P_NONE;
	if (back || desktop) {
		const char *region = back ? "back" : "cancel";
		ground(p, cr, region, 24, HEAD_Y - 28, 56, 56, false);
		ui_icon(cr, back ? "chevron-left" : "close", 52, HEAD_Y, 28, UI_TEXT, 1);
		cairo_restore(cr);
		ui_tip(p, region, back ? T("Back", "上一页") : T("Cancel", "取消"));
	}
	if (!only_eyes) {
		static const int numbers[] = {[P_LANGUAGE] = 1, [P_WEAR] = 2, [P_EYES] = 3, [P_GOOD] = 3, [P_BAD] = 3, [P_PINCH] = 4,
		                              [P_SCROLL] = 5, [P_NETWORK] = 6, [P_END] = 6};
		bool one_more = page == P_NETWORK || needs_network();
		char text[32];
		snprintf(text, sizeof(text), "%d / %d", numbers[page] + (page == P_END && one_more), one_more ? 7 : 6);
		struct ui_text st = small_style;
		st.align = UI_RIGHT;
		ui_text_mid(cr, text, PAGE_W - 120, HEAD_Y, 80, st);
	}
}

static void
circle(cairo_t *cr, double cx, double cy, double r, uint32_t rgb, double line) // line: the width of its edge, 0: filled
{
	cairo_new_path(cr);
	cairo_arc(cr, cx, cy, r - line / 2, 0, 2 * M_PI);
	ui_color(cr, rgb, 1);
	if (line > 0) {
		cairo_set_line_width(cr, line);
		cairo_stroke(cr);
	} else {
		cairo_fill(cr);
	}
}

// Three circles, one after the other: far to the left, far to the right, in the middle.
static void
draw_rings(struct panel *p, cairo_t *cr)
{
	static const double at[RINGS] = {150, 490, 320};
	const double cy = 196, r = DOT_D / 2;
	for (int i = 0; i < RINGS; i++) {
		if (i == ring) {
			ground(p, cr, "ring", at[i] - r, cy - r, DOT_D, DOT_D, true);
			circle(cr, at[i], cy, 10, UI_TEXT, 0);
			cairo_restore(cr);
		} else if (i < ring) {
			circle(cr, at[i], cy, r, UI_TILE, 0);
			ui_icon(cr, "check", at[i], cy, 40, UI_TEXT, 1);
		} else {
			circle(cr, at[i], cy, r, UI_TILE_HOT, 4);
		}
	}
}

static void
draw_practice(struct panel *p, cairo_t *cr)
{
	const double w = PAGE_W - 2 * VIEW_X, max = scroll_max(), bar = VIEW_H * VIEW_H / (VIEW_H + max);
	ui_region(p, "text", UI_SCROLL, VIEW_X, VIEW_Y, w, VIEW_H);
	ui_box(cr, VIEW_X, VIEW_Y, w, VIEW_H, 20, UI_TILE, 0.6);
	cairo_save(cr);
	cairo_rectangle(cr, VIEW_X, VIEW_Y + 4, w, VIEW_H - 8);
	cairo_clip(cr);
	ui_text(cr, practice(), VIEW_X + VIEW_PAD, VIEW_Y + VIEW_PAD - scroll, text_w(), read_style);
	cairo_restore(cr);
	double y = VIEW_Y + 12 + (max > 0 ? scroll / max : 0) * (VIEW_H - 24 - bar);
	ui_box(cr, VIEW_X + w - 11, y, 3, bar, 1.5, UI_TEXT, 0.35);
}

static void
draw_dots(cairo_t *cr, struct panel *p)
{
	const char *title = T("Keep your head still,\nlook at the dot, pinch", "头别动，\n用眼睛看圆点，捏一下");
	char text[96];
	int left = 0;
	for (int i = 0; i < DOTS; i++) {
		left += !taken[i];
	}
	snprintf(text, sizeof(text), T("Five dots, %d to go", "一共五个点，还剩 %d 个"), left);
	struct ui_text big = title_style, small = text_style;
	big.lines = 3;
	small.rgb = why == W_NONE ? UI_TEXT2 : UI_WARN;
	const char *below = why == W_NONE ? text : T(whys[why].en, whys[why].zh);
	double x = dots[dot].x, y = dots[dot].y, r = DOT_D / 2;
	// The dot in the middle has the title above it and the rest below it. One in a corner has all of it beside it.
	bool middle = dot == 0;
	double side = middle ? 56 : 160, w = DOTS_W - 2 * side, h = ui_text_height(title, w, big);
	double top = middle ? y - r - 32 - h : (DOTS_H - h - 20 - ui_text_height(below, w, small)) / 2;
	ui_text(cr, title, side, top, w, big);
	ui_text(cr, below, side, middle ? y + r + 32 : top + h + 20, w, small);
	ui_text_mid(cr, T("Not now: press the function key four times", "不想校准：按四下功能键"), 160, DOTS_H - 32, DOTS_W - 320, small_style);
	ui_region(p, "dot", UI_AREA, x - r, y - r, DOT_D, DOT_D);
	circle(cr, x, y, r, 0x6FA3F2, 4);
	circle(cr, x, y, 10, UI_TEXT, 0);
}

static void
draw_buttons(struct panel *p, cairo_t *cr, const struct words *w)
{
	if (page == P_LANGUAGE) {
		button(p, cr, "zh", "中文", LEFT_X, ui_chinese());
		button(p, cr, "en", "English", RIGHT_X, !ui_chinese());
		return;
	}
	bool two = w->go && w->other;
	if (w->other) {
		button(p, cr, "other", w->other, two ? LEFT_X : (PAGE_W - BUTTON_W) / 2, false);
	}
	if (w->go) {
		button(p, cr, "go", w->go, two ? RIGHT_X : (PAGE_W - BUTTON_W) / 2, true);
	}
}

static void
draw(struct panel *p, cairo_t *cr)
{
	ui_plate(cr, 0, 0, p->w, p->h, 40);
	ui_region(p, "plate", UI_AREA, 0, 0, p->w, p->h); // the dot of the head lies on it also between the buttons
	if (page == P_DOTS) {
		draw_dots(cr, p);
		return;
	}
	struct words w = words();
	draw_top(p, cr);
	ui_text_mid(cr, w.title, 100, HEAD_Y, PAGE_W - 200, title_style);
	bool practises = page == P_PINCH || page == P_SCROLL;
	double h = ui_text_height(w.text, PAGE_W - 2 * SIDE, text_style);
	ui_text(cr, w.text, SIDE, practises ? TEXT_Y : TEXT_MID - h / 2, PAGE_W - 2 * SIDE, text_style);
	if (page == P_PINCH) {
		draw_rings(p, cr);
	} else if (page == P_SCROLL) {
		draw_practice(p, cr);
	}
	draw_buttons(p, cr, &w);
	const char *en = "Turn your head to put the dot on a button, then pinch. Or turn the crown, and press it.";
	const char *zh = "转头把圆点对准按钮，捏一下。也可以转旋钮选，按一下";
	if (page == P_LANGUAGE) { // nobody has said yet which one can be read
		ui_text_mid(cr, zh, 32, 374, PAGE_W - 64, small_style);
		ui_text_mid(cr, en, 32, 396, PAGE_W - 64, small_style);
	} else if (!eyes_now()) {
		ui_text_mid(cr, T(en, zh), 32, 384, PAGE_W - 64, small_style);
	}
}

/*
 * What the user does.
 */

static void
click(struct panel *p, const char *region, double x, double y)
{
	(void)p;
	(void)x;
	(void)y;
	clicked(region);
}

static void
hover(struct panel *p)
{
	if (target(p->hot) >= 0) {
		choose(p->hot);
	} else if (inherited) {
		choose_main(); // the button of this name is somewhere else on this page
	}
}

// Not further than there is text. Whoever has seen the end of it can go on.
static void
scroll_to(double y)
{
	scroll = fmin(fmax(y, 0), scroll_max());
	panel_redraw_region(&panel, "text");
	if (!all_read && scroll > scroll_max() - 8) {
		all_read = true;
		choose_main();
		panel_redraw(&panel);
	}
}

static void
drag(struct panel *p, const char *region, enum ui_phase phase, double x, double y, double dx, double dy)
{
	(void)p;
	(void)x;
	(void)y;
	(void)dx;
	static double from;
	if (page != P_SCROLL || strcmp(region, "text") != 0) {
		return;
	}
	if (phase == UI_BEGIN) {
		from = scroll + dy;
	}
	scroll_to(from - dy);
}

static void
shown(struct panel *p, bool on, const char *why_not)
{
	(void)p;
	(void)why_not;
	if (page == P_DOTS && on) {
		look_soon();
	} else if (page == P_DOTS) {
		open_page(P_EYES); // psl-spaced has forgotten the points it had (4.6)
	}
}

static struct panel panel = {.id = "setup", .kind = "setup", .w = PAGE_W, .h = PAGE_H, .draw = draw, .click = click,
                             .hold = click, .drag = drag, .hover = hover, .shown = shown};

/*
 * The card that offers the calibration (9.13). It stands where notifications pop up; they wait meanwhile.
 */

#define CARD_S 10.0    // how long it stays
#define CARD_MIN_S 1.0 // how long it stays at least after it has been pointed at

static enum
{
	C_NONE,
	C_LOST, // the eyes cannot be seen
	C_HEAD, // four presses of the function key: the head points from now on
} card_is;
static struct panel card;
static double card_left;  // seconds it stays from now on
static double card_since; // ui_now() since when this runs down; 0: it does not
static int card_timer;

void
setup_card_end(void)
{
	if (card_is != C_NONE) {
		card_is = C_NONE;
		card_since = 0;
		ui_timer_stop(&card_timer);
		panel_hide(&card);
		notes_quiet(QUIET_CARD, false);
	}
}

static void
card_over(void *data)
{
	(void)data;
	card_timer = 0;
	setup_card_end();
}

static void
card_count(void)
{
	if (card_since > 0) {
		card_left = fmax(card_left - (ui_now() - card_since), CARD_MIN_S);
		card_since = 0;
	}
	ui_timer_stop(&card_timer);
	if (card_is != C_NONE && card.on && !card.hot[0]) {
		card_since = ui_now();
		card_timer = ui_timer(card_left, card_over, NULL);
	}
}

static void
card_begin(int what)
{
	if (shell_mode != MODE_OPEN || !seen || lessons_on()) {
		return; // the card of a lesson is in that place, and speaks of the head by itself
	}
	card_is = what;
	card_left = CARD_S;
	card_since = 0;
	notes_quiet(QUIET_CARD, true);
	panel_add(&card);
	panel_redraw(&card);
	panel_show(&card, NULL);
	card_count();
}

static void
card_draw(struct panel *p, cairo_t *cr)
{
	bool lit = ui_hot(p, "go") || ui_down(p, "go"), head = card_is == C_HEAD;
	const double bw = 116, bh = 48, x = 72, bx = p->w - 20 - bw, w = bx - 12 - x;
	ui_region(p, "go", UI_BUTTON, 0, 0, p->w, p->h); // all of it: who has to use it does not aim well
	ui_plate(cr, 0, 0, p->w, p->h, 28);
	if (lit) {
		ui_box(cr, 0, 0, p->w, p->h, 28, UI_TILE_HOT, 0.7);
		ui_ring(cr, 0, 0, p->w, p->h, 28);
	}
	ui_icon(cr, head ? "head" : "eye", 38, p->h / 2, 32, UI_TEXT, 1);
	struct ui_text title = {.size = 16, .weight = 600}, body = {.size = 14, .weight = 400, .rgb = UI_TEXT2, .lines = 2};
	const char *first = head ? T("Pointing with the head now", "现在用头指") : T("Your eyes cannot be seen", "眼睛没跟上，先用头指");
	const char *second = head ? T("Calibrate if the eyes are not accurate", "眼睛不准就重新校准")
	                          : T("Move the dot with your head, and pinch", "转头让圆点对准目标，再捏合");
	double h1 = ui_text_height(first, w, title), h2 = ui_text_height(second, w, body), top = (p->h - h1 - 4 - h2) / 2;
	ui_text(cr, first, x, top, w, title);
	ui_text(cr, second, x, top + h1 + 4, w, body);
	ui_box(cr, bx, (p->h - bh) / 2, bw, bh, bh / 2, UI_ACCENT, 1);
	title.align = UI_CENTER;
	ui_text_mid(cr, T("Calibrate", "重新校准"), bx + 8, p->h / 2, bw - 16, title);
}

static void begin(bool from_desktop, bool eyes, enum page first);

static void
card_click(struct panel *p, const char *region, double x, double y)
{
	(void)p;
	(void)region;
	(void)x;
	(void)y;
	if (card_is != C_NONE) {
		setup_card_end();
		begin(true, true, P_DOTS);
	}
}

static void
card_hover(struct panel *p)
{
	(void)p;
	card_count();
}

static void
card_shown(struct panel *p, bool on, const char *why_not)
{
	(void)why_not;
	if (!on && !panel_wanted(p)) {
		setup_card_end(); // somebody else has closed it
	} else {
		card_count();
	}
}

static struct panel card = {.id = "eyes", .kind = "popup", .w = 480, .h = 88, .draw = card_draw, .click = card_click,
                            .hold = card_click, .hover = card_hover, .shown = card_shown};

/*
 * Begin and end.
 */

static void
begin(bool from_desktop, bool eyes, enum page first)
{
	desktop = from_desktop;
	only_eyes = eyes;
	calibrated = false;
	remember();
	settings_with_head(true);
	open_page(first);
	panel_add(&panel);
	panel_show(&panel, NULL);
	mode_ask(MODE_SETUP);
}

void
setup_begin(bool from_desktop)
{
	if (!from_desktop || shell_mode == MODE_OPEN) {
		begin(from_desktop, false, P_LANGUAGE);
	}
}

void
setup_eyes(void)
{
	if (!seen) {
		toast_icon("eye", T("There are no data from the eyes", "没有眼睛的数据"));
	} else if (shell_mode == MODE_OPEN) {
		begin(true, true, P_EYES);
	}
}

bool
setup_going_on(void)
{
	return page != P_NONE;
}

void
setup_end(void)
{
	if (page == P_NONE) {
		return;
	}
	page = P_NONE; // psl-spaced has stopped measuring by itself when the mode changed
	ui_timer_stop(&look_timer);
	panel_hide(&panel);
	if (desktop) { // finish() has not been there: it is cancelled
		copy_str(settings.language, sizeof(settings.language), before.language);
		copy_str(settings.pointing, sizeof(settings.pointing), before.pointing);
		copy_str(settings.eyes, sizeof(settings.eyes), before.eyes);
		settings_changed();
	}
	settings_with_head(false);
}

bool
setup_eyes_there(void)
{
	return seen || setup_eyes_point(); // in a picture that --shots makes: while the setting is "eyes"
}

/*
 * What psl-spaced says.
 */

static void
set_lost(bool now)
{
	lost = now;
	if (lost && (page == P_DOTS || (page == P_EYES && !calibrated) || (page == P_BAD && why != W_LOST))) {
		fail(W_LOST);
	}
	panel_redraw(&panel); // the texts say what points
	if (lost) {
		card_begin(C_LOST);
	} else if (card_is == C_LOST) {
		setup_card_end();
	}
}

static void
on_answer(const struct sm_msg *m)
{
	int n = sm_int_or(m, "n", -1);
	const char *six = sm_get(m, "p");
	if (sm_get(m, "fit") && sm_int_or(m, "fit", 0) && six && six[0]) {
		fitted(six);
	} else if (sm_get(m, "fit") && n >= 0 && n < DOTS) {
		taken[n] = false; // only this one once more, the others still count
		dot = n;
		not_taken(n, W_FIT);
		look_soon();
	} else if (sm_get(m, "fit")) {
		fail(W_FIT);
	} else if (n == dot && sm_int_or(m, "ok", 0)) {
		dot_taken();
	} else if (n == dot) { // psl-spaced goes on waiting for it
		enum why w = W_LOST;
		while (w < W_FIT && strcmp(whys[w].name, sm_get_or(m, "why", "")) != 0) {
			w++;
		}
		not_taken(n, w < W_FIT ? w : W_MOVING);
	}
}

static void
message(const struct sm_msg *m)
{
	if (!strcmp(m->verb, "hello")) {
		set_lost(false); // it says so again when it is so
		if (page == P_DOTS) {
			open_page(P_EYES);
		}
	} else if (!strcmp(m->verb, "eyes") && sm_get(m, "lost")) {
		set_lost(sm_int_or(m, "lost", 0) != 0);
	} else if (!strcmp(m->verb, "eyes") && sm_get(m, "seen")) {
		seen = true;
		shell_changed(CH_MODE | CH_STATUS); // the tile in the control centre can be used now
		if (lost) {
			card_begin(C_LOST);
		}
	} else if (!strcmp(m->verb, "eyes") && page == P_DOTS) {
		on_answer(m);
	}
}

// Four presses of the function key (6.2, 6.10). false: from the one to the other, as always.
static bool
pointing(void)
{
	if (shell_mode == MODE_OPEN && !strcmp(settings.pointing, "eyes") && seen && !lessons_on()) {
		use_head();
		card_begin(C_HEAD); // it says it instead of a short message, and what to do about eyes that are off
	} else if (shell_mode != MODE_SETUP) {
		return false;
	} else if (page == P_DOTS && desktop) {
		mode_ask(MODE_OPEN);
	} else if (page >= P_EYES && page <= P_BAD) {
		without_eyes();
	} else {
		use_head();
		toast_icon("head", T("Pointing with the head", "用头指向"));
	}
	return true;
}

/*
 * The part.
 */

static bool
action(const char *name, const char *by)
{
	(void)by;
	if (!strcmp(name, "pointing")) {
		return pointing();
	}
	bool next = !strcmp(name, "next"), previous = !strcmp(name, "previous"), press = !strcmp(name, "choose");
	if (shell_mode != MODE_SETUP || !(next || previous || press)) {
		return false;
	}
	if (power_crown(name)) {
		return true;
	}
	const char *all[4];
	int n = targets(all), at = target(chosen);
	if (press) {
		clicked(chosen);
	} else if (n > 0) {
		choose(all[at < 0 ? 0 : (at + (next ? 1 : n - 1)) % n]);
	}
	return true;
}

static bool
command(int argc, char **argv)
{
	if (argc != 1 || !list_has("setup,eyes", argv[0])) {
		return false;
	}
	if (!strcmp(argv[0], "setup")) {
		setup_begin(true);
	} else {
		setup_eyes();
	}
	return true;
}

static void
changed(unsigned what)
{
	if (card_is == C_HEAD && !strcmp(settings.pointing, "eyes")) {
		setup_card_end();
	}
	if (page == P_NETWORK && !needs_network()) {
		open_page(P_END);
	} else if (page != P_NONE && (what & (CH_SETTINGS | CH_STATUS))) {
		panel_redraw(&panel);
	}
	if (page == P_SCROLL && (what & CH_SETTINGS)) {
		scroll_to(scroll); // in another language the text may be shorter
	}
}

static void
shot(const char *dir, const char *suffix, enum page which, const char *hot)
{
	open_page(which);
	if (hot) {
		copy_str(chosen, sizeof(chosen), hot);
	}
	ui_shot(&panel, dir, suffix, hot, NULL);
}

static void
shots(const char *dir)
{
	bool network = status.has_network;
	shot(dir, "-language", P_LANGUAGE, NULL);
	desktop = true;
	shot(dir, "-language-cancel", P_LANGUAGE, "cancel");
	desktop = false;
	shot(dir, "-wear", P_WEAR, NULL);
	shot(dir, "-eyes", P_EYES, NULL);
	shot(dir, "-eyes-other", P_EYES, "other");
	static const char *const dot_names[DOTS] = {"-dot-0", "-dot-1", "-dot-2", "-dot-3", "-dot-4"};
	static const char *const why_names[] = {[W_LOST] = "-dot-lost", [W_HEAD] = "-dot-head", [W_MOVING] = "-dot-moving",
	                                        [W_FAR] = "-dot-far", [W_FIT] = "-dot-fit"};
	static const char *const bad_names[] = {[W_LOST] = "-bad-lost", [W_HEAD] = "-bad-head", [W_MOVING] = "-bad-moving",
	                                        [W_FAR] = "-bad-far", [W_FIT] = "-bad-fit"};
	open_page(P_DOTS);
	for (dot = 0; dot < DOTS; dot++) {
		ui_shot(&panel, dir, dot_names[dot], NULL, NULL);
		taken[dot] = true;
	}
	for (why = W_LOST; why <= W_FIT; why++) {
		dot = why == W_LOST ? 0 : why - 1;
		ui_shot(&panel, dir, why_names[why], NULL, NULL);
	}
	for (int w = W_LOST; w <= W_FIT; w++) {
		why = w;
		shot(dir, bad_names[w], P_BAD, NULL);
	}
	shot(dir, "-pinch-head", P_PINCH, NULL);
	only_eyes = desktop = true;
	shot(dir, "-only", P_EYES, NULL);
	only_eyes = desktop = false;
	calibrated = true;
	shot(dir, "-good", P_GOOD, NULL);
	shot(dir, "-eyes-again", P_EYES, NULL);
	shot(dir, "-pinch", P_PINCH, "other");
	ring = 1;
	copy_str(chosen, sizeof(chosen), "ring");
	ui_shot(&panel, dir, "-pinch-1", NULL, NULL);
	ring = 2;
	ui_shot(&panel, dir, "-pinch-2", "ring", "ring");
	shot(dir, "-scroll", P_SCROLL, NULL);
	scroll = scroll_max();
	all_read = true;
	choose_main();
	ui_shot(&panel, dir, "-scroll-end", NULL, NULL);
	status.has_network = false;
	shot(dir, "-network", P_NETWORK, NULL);
	status.has_network = network;
	shot(dir, "-end", P_END, NULL);
	shot(dir, "-end-back", P_END, "back");
	only_eyes = desktop = true;
	shot(dir, "-only-good", P_GOOD, NULL);
	only_eyes = desktop = calibrated = false;
	page = P_NONE;
	card_is = C_LOST;
	ui_shot(&card, dir, "-lost", NULL, NULL);
	card_is = C_HEAD;
	ui_shot(&card, dir, "-head", NULL, NULL);
	ui_shot(&card, dir, "-head-hot", "go", NULL);
	card_is = C_NONE;
}

const struct part part_setup = {.name = "setup", .changed = changed, .action = action, .command = command, .message = message,
                                .shots = shots};
