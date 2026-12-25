// SPDX-License-Identifier: BSL-1.0
/*
 * ui - what the panels of psl-shell are made of: the main loop, the connection to psl-spaced,
 * panels, and a small set of things to draw. desktop/docs/05-shell.md 8 and 9.
 *
 * A panel has one draw function that draws all of it from the present state, in dp, every time.
 * While it draws it says which rectangles can be pointed at (ui_region, or a widget that does it).
 * Which region is pointed at or pressed is in panel.hot and panel.down; the widgets look at it.
 * When something changes, the owner calls panel_redraw(); drawing happens once, before the loop
 * sleeps. Everything runs in one thread.
 */
#ifndef PSL_UI_H
#define PSL_UI_H

#include <cairo.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

struct sm_msg;
struct sm_out;

// Colours, 0xRRGGBB
#define UI_PLATE 0x14201F  // ground of a panel
#define UI_TEXT 0xF1F3F2
#define UI_TEXT2 0xC9D4D0  // less important text
#define UI_TILE 0x2A3B38   // ground of a button
#define UI_TILE_HOT 0x3D524E
#define UI_RING 0x3D86F5   // around what is pointed at
#define UI_ACCENT 0x1F5FBF // switches that are on, the main button
#define UI_DANGER 0xC4392C
#define UI_WARN 0xE0A030
#define UI_RING_W 4.0      // width of the ring (dp)
// Opacity of the dark grounds. The runtime blends in linear light, where a dark colour hides less of what is bright
// behind it than in a drawing program. These look there as 0.94 and 0.5 look here.
#define UI_PLATE_A 0.985
#define UI_DISC_A 0.7

/*
 * Main loop.
 */

typedef void (*ui_fd_fn)(int fd, short revents, void *data);
void ui_watch(int fd, short events, ui_fd_fn fn, void *data); // poll() events; replaces an earlier watch of this fd
void ui_unwatch(int fd);

typedef void (*ui_timer_fn)(void *data);
int ui_timer(double seconds, ui_timer_fn fn, void *data); // runs once; returns its number, > 0
void ui_timer_stop(int *timer);                           // stops it and sets the number to 0; 0 is allowed
double ui_now(void);                                      // seconds, monotonic

// Runs a program in the background. done (may be NULL) gets its exit status (as from waitpid) and the first 4 KiB of
// what it wrote to its standard output. Returns false when it could not be started; done is not called then.
typedef void (*ui_done_fn)(int status, const char *out, void *data);
bool ui_spawn(const char *const argv[], ui_done_fn done, void *data);

int ui_run(void); // until ui_quit(); returns its argument
void ui_quit(int code);

/*
 * Connection to psl-spaced. It is made and made again by the loop; the panels do not notice.
 */

void ui_connect(const char *socket_path);
void ui_connect_fd(int fd); // a connection that is there already, once
bool ui_connected(void);
struct sm_out *ui_msg(const char *verb); // begins a message; one at a time
void ui_send(struct sm_out *m);          // sends it; nothing happens without a connection
// Messages that are not about a panel (window, gone, resize, action, immersion, cmd, error, and hello after every
// connection). Set before ui_run().
extern void (*ui_on_message)(const struct sm_msg *m);
// Called before the panels are drawn and the loop sleeps. Set before ui_run().
extern void (*ui_before_draw)(void);

/*
 * Panels.
 */

enum ui_phase
{
	UI_BEGIN,
	UI_MOVE,
	UI_END,
	UI_CANCEL,
};

enum ui_kind // of a region, 05-shell.md 8.2
{
	UI_BUTTON,
	UI_MOVES,
	UI_SLIDER,
	UI_SCROLL,
	UI_AREA,
};

struct panel
{
	// set by the owner before panel_add(); id and kind must stay valid
	const char *id;
	const char *kind; // "library", "bar" ...: 05-shell.md 3.6 to 3.8, 5.4
	double w, h;      // dp; change it with panel_size() afterwards
	int detail;       // it is drawn with so many times the pixels per dp of the others; 0: as many
	bool always;      // a toast that everybody may read: it is seen while the headset is locked, too (6.9)
	void (*draw)(struct panel *p, cairo_t *cr);
	// all of these may be NULL. x, y are dp in the panel. from here p may be dropped only with panel_drop_later()
	void (*click)(struct panel *p, const char *region, double x, double y);
	void (*hold)(struct panel *p, const char *region, double x, double y); // held still, then opened
	// Held still, and the hand is still closed: opens the menu of this region, and the press does nothing more (4.4).
	// false: it has none, and hold() comes when the hand opens
	bool (*menu)(struct panel *p, const char *region, double x, double y);
	void (*drag)(struct panel *p, const char *region, enum ui_phase phase, double x, double y, double dx, double dy);
	void (*hover)(struct panel *p); // p->hot has changed
	void (*shown)(struct panel *p, bool on, const char *why); // it became visible or not; why: sc_reason_name()
	void *data;

	// kept by ui.c, read only
	bool added;
	bool on;       // visible
	char hot[32];  // region that is pointed at, or ""
	char down[32]; // region that is pressed, or ""
	struct panel_priv *priv;
};

void panel_add(struct panel *p); // creates it, hidden, and draws it
void panel_drop(struct panel *p);
void panel_drop_later(struct panel *p, void (*then)(struct panel *p)); // drops it when the loop comes round; then may free it
void panel_size(struct panel *p, double w, double h);
void panel_redraw(struct panel *p);
void panel_redraw_region(struct panel *p, const char *region); // only this region and what is within 8 dp of it
void panel_show(struct panel *p, const char *from); // from: id of the panel or window the user acted on, or NULL
void panel_hide(struct panel *p);
void panel_hide_now(struct panel *p); // without fading out (3.11)
bool panel_wanted(const struct panel *p); // shown by panel_show() or by psl-spaced, and not hidden since
bool panel_coming(const struct panel *p); // it is wanted, and nobody has seen it yet
void panels_call_off(void); // 3.12: the user goes to another space. An exclusive panel that waits for its picture does not come up there
void panel_attach(struct panel *p, const char *parent, double x, double y, bool above, double lift); // 3.6
void panel_press_over(struct panel *p); // something else is there now: what is pressed at this moment is not for that (4.4)
// The region of this panel that the user acts on at this moment, while its click(), hold() or menu() runs. NULL: none
const char *panel_acted_on(const char *id);
struct panel *panel_find(const char *id);

/*
 * Drawing. All sizes are dp.
 */

// Declares a region. Only while the draw function of p runs.
void ui_region(struct panel *p, const char *name, enum ui_kind kind, double x, double y, double w, double h);
void ui_regions_clear(struct panel *p); // it is drawn once more from the beginning
// The name of a button, shown after it has been looked at for half a second, below it or above it (9.7). Only the name: how
// things stand is for the button itself to say. After ui_region() of this region.
void ui_tip(struct panel *p, const char *region, const char *text);
void ui_tip_above(struct panel *p, const char *region, const char *text);
bool ui_hot(const struct panel *p, const char *region);
bool ui_down(const struct panel *p, const char *region);

void ui_color(cairo_t *cr, uint32_t rgb, double alpha);
void ui_round(cairo_t *cr, double x, double y, double w, double h, double r); // a path; r is cut to half the shorter side
void ui_box(cairo_t *cr, double x, double y, double w, double h, double r, uint32_t rgb, double alpha); // filled
void ui_ring(cairo_t *cr, double x, double y, double w, double h, double r); // the blue ring, inside the rectangle
void ui_plate(cairo_t *cr, double x, double y, double w, double h, double r); // ground of a panel with a thin light edge
// A dark spot that gets thinner outwards: a light thing on it can be seen in front of a white wall.
void ui_shade(cairo_t *cr, double cx, double cy, double r);

enum ui_align
{
	UI_LEFT,
	UI_CENTER,
	UI_RIGHT,
};
struct ui_text
{
	double size;   // dp
	int weight;    // 400, 500, 600, 700; 0: 500
	uint32_t rgb;  // 0: UI_TEXT
	double alpha;  // 0: 1
	enum ui_align align;
	int lines;     // at most so many lines, new lines in the text included; 0: 1. What does not fit ends with an ellipsis
};
// Draws text with its top left corner at x, y in a column of width w. Returns the height it takes.
double ui_text(cairo_t *cr, const char *text, double x, double y, double w, struct ui_text style);
// The same, centred on the height cy.
void ui_text_mid(cairo_t *cr, const char *text, double x, double cy, double w, struct ui_text style);
double ui_text_width(const char *text, struct ui_text style);           // of one line
double ui_text_height(const char *text, double w, struct ui_text style);

// One of our own icons (icons/NAME.svg, 24 x 24, drawn in one colour), centred at cx, cy.
void ui_icon(cairo_t *cr, const char *name, double cx, double cy, double size, uint32_t rgb, double alpha);
// The icon of an application on a round ground: a PNG or SVG file, or the first letter of name when there is none.
void ui_app_icon(cairo_t *cr, const char *file, const char *name, double cx, double cy, double diameter);
// The files of such icons are read once. This forgets those that have changed since; false: none
bool ui_icons_changed(void);

// Widgets: they declare their region and draw themselves according to p->hot and p->down.
enum
{
	UI_ON = 1,      // a switch that is on, the main button: accent colour
	UI_FAINT = 2,   // not available now: drawn faint; can still be clicked (say why with a toast)
	UI_RED = 4,     // dangerous
	UI_FLAT = 8,    // no ground unless pointed at
};
// A round button of diameter d in the middle of a hit area of hw x hh.
void ui_round_button(struct panel *p, cairo_t *cr, const char *region, const char *icon, double cx, double cy, double d,
                     double hw, double hh, unsigned flags);
// The buttons below a panel, "home" and "close", where no plate is behind them (9.3): a sign that gets its ground when it is
// looked at, and a pale disc with a dark cross. Everybody knows what they do, so they have no names. The one to close is hh high.
void ui_home_button(struct panel *p, cairo_t *cr, double cx, double cy);
void ui_close_button(struct panel *p, cairo_t *cr, double cx, double cy, double hh);
// A pill with an icon and one or two lines of text (sub may be NULL).
void ui_pill(struct panel *p, cairo_t *cr, const char *region, const char *icon, const char *title, const char *sub,
             double x, double y, double w, double h, unsigned flags);
// A pill with a text in its middle. region NULL: it can be seen, but not clicked.
void ui_text_button(struct panel *p, cairo_t *cr, const char *region, const char *text, double x, double y, double w,
                    double h, unsigned flags);
// A slider, value 0 ... 1. ui_slider_at() says which value a point x of it stands for.
void ui_slider(struct panel *p, cairo_t *cr, const char *region, const char *icon, double value, double x, double y,
               double w, double h, unsigned flags);
double ui_slider_at(double x, double slider_x, double w, double h);

/*
 * Words. T("Close", "关闭") is the text in the language in use: Chinese when the settings or the locale ask for it
 * and an installed font has the characters, otherwise English.
 */

#define T(en, zh) (ui_chinese() ? (zh) : (en))
bool ui_chinese(void);
void ui_language(const char *setting); // "auto", "zh", "en"; the panels are drawn again
// The same for the applications: "LANG=...", or NULL for that of the system (the setting is "auto", or it has no such locale).
const char *ui_app_locale(void);

/*
 * Start, and pictures without psl-spaced (psl-shell --shots DIR).
 */

void ui_init(const char *data_dir, bool offline); // data_dir/icons
extern bool ui_offline;
// Writes DIR/<id><suffix>.png and checks the regions (05-shell.md 9 and 12). hot, down: regions to show as pointed at
// and pressed, or NULL. Problems are printed and counted.
void ui_shot(struct panel *p, const char *dir, const char *suffix, const char *hot, const char *down);
int ui_problems(void);

#endif
