// SPDX-License-Identifier: BSL-1.0
/*
 * candidates.c - Chinese with a real keyboard (desktop/docs/05-shell.md 9.8): its keys come here first, and a small bar at
 * the text cursor shows the words, one row of them with numbers. The pinyin stands in the text field itself.
 *
 * The keys come through a grab of zwp_input_method_v2. Those that are not for psl-pinyin go on to the application from a
 * virtual keyboard with the same keymap: sway does not send its keys into the grab, because both belong to one client.
 * Keys that mean something to sway, as those with Super, never come here.
 */
#define _GNU_SOURCE
#include "sway.h"
#include "typing.h"

#include "input-method-unstable-v2-client-protocol.h"
#include "virtual-keyboard-unstable-v1-client-protocol.h"

#include <linux/input-event-codes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#include <wayland-client.h>

#define TAP 0.5 // s, shift is pressed alone when it is not longer down

static struct
{
	struct zwp_input_method_keyboard_grab_v2 *grab; // NULL: the keys go straight to the application
	struct zwp_virtual_keyboard_v1 *keys;           // the way on
	struct xkb_context *context;
	struct xkb_state *state;
	char *map; // the text of the keymap
	size_t map_size;
	bool down[KEY_CNT];  // what is pressed, as far as it has come here
	bool there[KEY_CNT]; // and for the application, through us
	int rate, delay;     // of a key that is held: times per second, milliseconds
	struct
	{
		uint32_t code; // 0: none
		xkb_keysym_t sym;
		bool shift, pinyin;
		int timer;
	} held;         // it was not for the application, which therefore does not repeat it
	uint32_t alone; // shift, and nothing else has been pressed since
	double alone_at;
	bool bound; // sway has used a key for itself, and nothing has come here since then
} real;

static struct
{
	struct wl_pointer *pointer;
	struct wl_surface *surface; // NULL: there is no bar
	struct zwp_input_popup_surface_v2 *popup;
	char mark[8]; // or "": it shows the words
	int mark_timer;
	struct spot
	{
		double x, w;
		int word, turn; // a word, or -1, 1: further ones
	} spots[BAR_WORDS + 2];
	int nspots, hot, pressed; // -1: none
	double x, y;              // the pointer, or -1
} bar = {.hot = -1, .pressed = -1, .x = -1, .y = -1};

static uint32_t
now_ms(void)
{
	return (uint32_t)(uint64_t)(ui_now() * 1000);
}

/*
 * On to the application.
 */

void
real_send_key(uint32_t time, uint32_t code, bool pressed)
{
	// It has not seen the press when that was for the pinyin.
	if (real.map && real.there[code] != pressed) {
		real.there[code] = pressed;
		zwp_virtual_keyboard_v1_key(real.keys, time, code, pressed);
	}
}

void
real_send_mods(const uint32_t mods[4])
{
	if (real.map) {
		zwp_virtual_keyboard_v1_modifiers(real.keys, mods[0], mods[1], mods[2], mods[3]);
	}
}

/*
 * The grab.
 */

static void
again(void *data)
{
	(void)data;
	real.held.timer = 0;
	typing_real_key(now_ms(), real.held.code, false, real.held.sym, real.held.shift, false, real.held.pinyin);
}

static void
let_go(void)
{
	ui_timer_stop(&real.held.timer);
	real.held.code = 0;
}

void
real_taken(uint32_t code, xkb_keysym_t sym, bool shift, bool pinyin)
{
	if (!real.down[code] || real.rate <= 0 || typing_is_char(sym)) {
		return;
	}
	double wait = code == real.held.code ? 1.0 / real.rate : real.delay / 1000.0;
	let_go();
	real.held.code = code;
	real.held.sym = sym;
	real.held.shift = shift;
	real.held.pinyin = pinyin;
	real.held.timer = ui_timer(wait, again, NULL);
}

void
real_let_go(void)
{
	let_go();
	real.alone = 0;
	for (uint32_t code = 0; code < KEY_CNT; code++) {
		real_send_key(now_ms(), code, false);
	}
	if (real.grab && real.state) {
		// What is locked stays. The others count again when the keys do.
		int none = keys_held() ? 0 : ~0;
		real_send_mods((uint32_t[4]){xkb_state_serialize_mods(real.state, XKB_STATE_MODS_DEPRESSED & none),
		                             xkb_state_serialize_mods(real.state, XKB_STATE_MODS_LATCHED & none),
		                             xkb_state_serialize_mods(real.state, XKB_STATE_MODS_LOCKED),
		                             xkb_state_serialize_layout(real.state, XKB_STATE_LAYOUT_EFFECTIVE)});
	}
}

static void
on_keymap(void *data, struct zwp_input_method_keyboard_grab_v2 *grab, uint32_t format, int32_t fd, uint32_t size)
{
	(void)data;
	(void)grab;
	char *map = format == WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1 && size ? mmap(NULL, size, PROT_READ, MAP_PRIVATE, fd, 0) : MAP_FAILED;
	// Every grab begins with one. Nearly always our own keyboard has got it already.
	if (map != MAP_FAILED && (size != real.map_size || memcmp(map, real.map, size) != 0)) {
		struct xkb_keymap *keymap = xkb_keymap_new_from_buffer(real.context, map, strnlen(map, size), XKB_KEYMAP_FORMAT_TEXT_V1,
		                                                       XKB_KEYMAP_COMPILE_NO_FLAGS);
		char *copy = keymap ? malloc(size) : NULL;
		if (copy) {
			free(real.map);
			real.map = memcpy(copy, map, size);
			real.map_size = size;
			xkb_state_unref(real.state);
			real.state = xkb_state_new(keymap);
			zwp_virtual_keyboard_v1_keymap(real.keys, format, fd, size);
		}
		xkb_keymap_unref(keymap);
	}
	if (map != MAP_FAILED) {
		munmap(map, size);
	}
	close(fd);
}

// The keys of the number pad are for the pinyin what the others are. The application gets the key itself.
static xkb_keysym_t
common(xkb_keysym_t sym)
{
	switch (sym) {
	case XKB_KEY_KP_Enter: return XKB_KEY_Return;
	case XKB_KEY_KP_Delete: return XKB_KEY_Delete;
	case XKB_KEY_ISO_Left_Tab: return XKB_KEY_Tab;
	}
	return sym >= XKB_KEY_KP_Home && sym <= XKB_KEY_KP_End         ? sym - XKB_KEY_KP_Home + XKB_KEY_Home
	       : sym >= XKB_KEY_KP_Multiply && sym <= XKB_KEY_KP_Equal ? sym - XKB_KEY_KP_Multiply + '*'
	                                                               : sym;
}

// Where a PIN is typed the number pad has digits, also without Num Lock: nobody sees that light with a headset on.
static xkb_keysym_t
for_pin(xkb_keysym_t sym)
{
	return sym >= XKB_KEY_KP_Home && sym <= XKB_KEY_KP_Insert ? (xkb_keysym_t)"7486293150"[sym - XKB_KEY_KP_Home] : common(sym);
}

static void
on_key(void *data, struct zwp_input_method_keyboard_grab_v2 *grab, uint32_t serial, uint32_t time, uint32_t code, uint32_t state)
{
	(void)data;
	(void)grab;
	(void)serial;
	bool pressed = state == WL_KEYBOARD_KEY_STATE_PRESSED;
	// sway keeps the key of a binding to itself, but its release comes here.
	if (code >= KEY_CNT || pressed == real.down[code] || !real.state) {
		real.alone = 0;
		return;
	}
	xkb_keysym_t sym = xkb_state_key_get_one_sym(real.state, code + 8);
	sym = keys_held_by(HOLD_PAD) ? for_pin(sym) : common(sym);
	bool shift = xkb_state_mod_name_is_active(real.state, XKB_MOD_NAME_SHIFT, XKB_STATE_MODS_EFFECTIVE) > 0;
	bool ctrl = xkb_state_mod_names_are_active(real.state, XKB_STATE_MODS_EFFECTIVE, XKB_STATE_MATCH_ANY, XKB_MOD_NAME_CTRL,
	                                           XKB_MOD_NAME_ALT, XKB_MOD_NAME_LOGO, NULL) > 0;
	bool others = memchr(real.down, true, sizeof(real.down));
	real.down[code] = pressed;
	if (pressed || code == real.held.code) {
		let_go();
	}
	typing_real_key(time, code, !pressed, sym, shift, ctrl, false);
	if (pressed) {
		real.alone = (sym == XKB_KEY_Shift_L || sym == XKB_KEY_Shift_R) && !others && !real.bound ? code : 0;
		real.alone_at = ui_now();
	} else if (code == real.alone) {
		real.alone = 0;
		if (ui_now() - real.alone_at < TAP) {
			typing_aside();
		}
	}
}

void
real_bound(void)
{
	real.alone = 0;
	real.bound = true;
}

void
real_heard(void)
{
	real.bound = false;
}

static void
on_modifiers(void *data, struct zwp_input_method_keyboard_grab_v2 *grab, uint32_t serial, uint32_t depressed, uint32_t latched,
             uint32_t locked, uint32_t group)
{
	(void)data;
	(void)grab;
	(void)serial;
	if (real.state) {
		xkb_state_update_mask(real.state, depressed, latched, locked, 0, 0, group);
		typing_real_mods(depressed, latched, locked, group);
	}
}

static void
on_repeat_info(void *data, struct zwp_input_method_keyboard_grab_v2 *grab, int32_t rate, int32_t delay)
{
	(void)data;
	(void)grab;
	real.rate = rate;
	real.delay = delay;
}

static const struct zwp_input_method_keyboard_grab_v2_listener grab_events = {
    .keymap = on_keymap,
    .key = on_key,
    .modifiers = on_modifiers,
    .repeat_info = on_repeat_info,
};

static void
end_grab(void)
{
	let_go();
	real.alone = 0;
	memset(real.down, 0, sizeof(real.down));
	if (real.grab) {
		zwp_input_method_keyboard_grab_v2_release(real.grab);
		real.grab = NULL;
	}
}

void
real_fit(bool want, bool busy)
{
	if (want && !real.grab && typing_wl.keys_manager && typing_wl.text) {
		if (!real.keys) {
			real.keys = zwp_virtual_keyboard_manager_v1_create_virtual_keyboard(typing_wl.keys_manager, typing_wl.seat);
		}
		if (!real.context) {
			real.context = xkb_context_new(XKB_CONTEXT_NO_ENVIRONMENT_NAMES);
		}
		real.grab = zwp_input_method_v2_grab_keyboard(typing_wl.text);
		zwp_input_method_keyboard_grab_v2_add_listener(real.grab, &grab_events, NULL);
	} else if (!want && real.grab && !busy) {
		// The releases of these keys will not come, neither here nor to the application.
		for (uint32_t code = 0; code < KEY_CNT; code++) {
			real_send_key(now_ms(), code, false);
		}
		end_grab();
		real_left();
	}
}

/*
 * The small bar. sway puts it below the text cursor, or above it when there is no room.
 *
 * When the window with the cursor closes, sway 1.12 hangs it on that window once more. The next text field that gets the
 * focus then makes sway use memory that is not there any more, and sway ends, with everything that runs in it. When a dialog
 * goes, or the window behind one, sway itself gives the keyboard to the other of the two at once. So there is no bar while
 * another window is in the same workspace (the words stand behind the pinyin, typing.c). For a window that is alone in its
 * workspace the shell says who comes next, and the bar is gone by then. It exists only while it can be seen, and it goes
 * before a key that may close the window does.
 */

#define PAD 4.0      // at both ends
#define ROW 50.0     // it is one row
#define SHORTEST 56.0
#define NUMBER 30.0  // of a word goes to its number and the edges
#define ARROW 56.0   // to further words
#define MARK 48.0    // the language, for a moment

static const struct ui_text word_style = {.size = 22}, number_style = {.size = 13, .rgb = UI_TEXT2},
                            wait_style = {.size = 18, .rgb = UI_TEXT2};

static const char *
wait_text(void)
{
	return T("Getting the words ready …", "正在准备词库…");
}

static const struct pinyin *
words(void)
{
	return typing_more.n ? &typing_more : &typing_words;
}

static double
add_spot(struct spot *spots, int *n, double x, double w, int word, int turn)
{
	spots[(*n)++] = (struct spot){x, w, word, turn};
	return x + w;
}

// Puts words side by side, as many as have room, and an arrow for each side on which there are others. Returns how many words
// that are. sway lets the bar begin at the cursor, or end there when it does not fit and has more room on that side: one of the
// two always has half the window, and nobody says which.
static int
place_words(struct spot spots[BAR_WORDS + 2], int *nspots, double *width)
{
	const struct pinyin *p = words();
	const struct win *win = win_focused();
	const double own = win ? floor(win->w) : 1280, room = fmin(fmin(fmax(floor(own / 2), 300), 740), own);
	for (int n = p->n < BAR_WORDS ? p->n : BAR_WORDS;; n--) {
		bool back = p->from > 0, forth = p->more || p->n > n;
		const double longest = n > 1 ? room : fmax(room - 2 * PAD - ARROW * (back + forth), SHORTEST); // the only one is cut
		double x = PAD;
		*nspots = 0;
		for (int i = 0; i < n; i++) {
			double w = fmax(ceil(ui_text_width(p->word[i], word_style)) + NUMBER, SHORTEST);
			x = add_spot(spots, nspots, x, fmin(w, longest), p->from + i, 0);
		}
		x = back ? add_spot(spots, nspots, x, ARROW, 0, -1) : x;
		x = forth ? add_spot(spots, nspots, x, ARROW, 0, 1) : x;
		*width = x + PAD;
		if (*width <= room || n <= 1) {
			return n;
		}
	}
}

int
real_shows(void)
{
	struct spot spots[BAR_WORDS + 2];
	int nspots;
	double width;
	return place_words(spots, &nspots, &width);
}

static void
draw_words(cairo_t *cr, double w, double h)
{
	const struct pinyin *p = words();
	ui_plate(cr, 0, 0, w, h, 14);
	if (typing_waits()) {
		ui_text_mid(cr, wait_text(), PAD + 10, h / 2, w - 2 * PAD - 20, wait_style);
	}
	for (int i = 0; i < bar.nspots; i++) {
		const struct spot *s = &bar.spots[i];
		const double y = 3, bh = h - 2 * y;
		bool hot = i == bar.hot;
		if (hot || i == 0) {
			ui_box(cr, s->x + 1, y, s->w - 2, bh, 10, hot ? UI_TILE_HOT : UI_TILE, 1);
		}
		if (s->turn) {
			ui_icon(cr, s->turn > 0 ? "chevron-right" : "chevron-left", s->x + s->w / 2, h / 2, 22, UI_TEXT, 1);
		} else {
			const char number[] = {(char)('1' + i), 0};
			ui_text_mid(cr, number, s->x + 10, h / 2 + 1, 12, number_style);
			ui_text_mid(cr, p->word[s->word - p->from], s->x + 22, h / 2, s->w - NUMBER + 2, word_style); // 2: rounding
		}
		if (hot) {
			ui_ring(cr, s->x + 1, y, s->w - 2, bh, 10);
		}
	}
}

static void
draw_mark(cairo_t *cr, double w, double h)
{
	ui_plate(cr, 0, 0, w, h, 14);
	ui_text_mid(cr, bar.mark, 0, h / 2, w, (struct ui_text){.size = 24, .weight = 600, .align = UI_CENTER});
}

static void
on_release(void *data, struct wl_buffer *buffer)
{
	(void)data;
	wl_buffer_destroy(buffer);
}

static const struct wl_buffer_listener buffer_events = {.release = on_release};

static bool
can_show(void)
{
	return typing_wl.text && typing_wl.compositor && typing_wl.shm;
}

// Draws the bar into a new buffer. The screens of the windows have one pixel per dp.
static void
show(double w, double h, void (*draw)(cairo_t *cr, double w, double h))
{
	int stride = (int)w * 4;
	size_t size = (size_t)stride * (size_t)h;
	int fd = memfd_create("psl-shell-words", MFD_CLOEXEC);
	void *map = fd >= 0 && ftruncate(fd, (off_t)size) == 0 ? mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0) : MAP_FAILED;
	if (map == MAP_FAILED) {
		perror("psl-shell: the words at the cursor");
		if (fd >= 0) {
			close(fd);
		}
		return;
	}
	cairo_surface_t *surface = cairo_image_surface_create_for_data(map, CAIRO_FORMAT_ARGB32, (int)w, (int)h, stride);
	cairo_t *cr = cairo_create(surface);
	draw(cr, w, h);
	cairo_destroy(cr);
	cairo_surface_destroy(surface);
	munmap(map, size);
	struct wl_shm_pool *pool = wl_shm_create_pool(typing_wl.shm, fd, (int32_t)size);
	struct wl_buffer *buffer = wl_shm_pool_create_buffer(pool, 0, (int)w, (int)h, stride, WL_SHM_FORMAT_ARGB8888);
	wl_buffer_add_listener(buffer, &buffer_events, NULL);
	wl_shm_pool_destroy(pool);
	close(fd);
	if (!bar.surface) {
		bar.surface = wl_compositor_create_surface(typing_wl.compositor);
		bar.popup = zwp_input_method_v2_get_input_popup_surface(typing_wl.text, bar.surface);
	}
	wl_surface_attach(bar.surface, buffer, 0, 0);
	wl_surface_damage(bar.surface, 0, 0, (int)w, (int)h);
	wl_surface_commit(bar.surface);
}

static void
hide(void)
{
	if (bar.surface) {
		zwp_input_popup_surface_v2_destroy(bar.popup);
		wl_surface_destroy(bar.surface);
		bar.surface = NULL;
	}
	bar.nspots = 0;
	bar.pressed = -1;
	bar.x = bar.y = -1; // the pointer enters the next one
}

static int
spot_at(double x, double y)
{
	for (int i = 0; i < bar.nspots; i++) {
		if (y >= 0 && x >= bar.spots[i].x && x < bar.spots[i].x + bar.spots[i].w) {
			return i;
		}
	}
	return -1;
}

void
real_words(void)
{
	bool never = typing_words_behind();
	if (real.grab && can_show() && typing_by_real() && !never && (typing_waits() || (typing_words.input[0] && words()->n))) {
		ui_timer_stop(&bar.mark_timer);
		bar.mark[0] = 0;
		double w = ceil(ui_text_width(wait_text(), wait_style)) + 2 * PAD + 21;
		if (typing_waits()) {
			bar.nspots = 0;
		} else {
			place_words(bar.spots, &bar.nspots, &w);
		}
		bar.hot = spot_at(bar.x, bar.y);
		show(w, ROW, draw_words);
	} else if (!bar.mark[0] || typing_words.input[0] || never) {
		real_left(); // the language stays there until the next key
	}
}

void
real_left(void)
{
	ui_timer_stop(&bar.mark_timer);
	bar.mark[0] = 0;
	hide();
}

static void
mark_over(void *data)
{
	(void)data;
	bar.mark_timer = 0;
	real_left();
	typing_flush();
}

// Says it at the cursor, where the eyes are, unless the keyboard on the screen shows it.
void
real_aside(bool chinese)
{
	if (!real.grab || !can_show() || keyboard_on()) {
		return;
	}
	if (typing_words_behind()) {
		typing_say(chinese);
		return;
	}
	copy_str(bar.mark, sizeof(bar.mark), chinese ? "中" : "英");
	bar.nspots = 0;
	show(MARK, MARK, draw_mark);
	ui_timer_stop(&bar.mark_timer);
	bar.mark_timer = ui_timer(1, mark_over, NULL);
}

/*
 * The pointer: a pinch at the bar arrives as a click.
 */

static void
point(double x, double y)
{
	bar.x = x;
	bar.y = y;
	if (spot_at(x, y) != bar.hot && !bar.mark[0]) {
		real_words();
		typing_flush();
	}
}

static void
on_enter(void *data, struct wl_pointer *pointer, uint32_t serial, struct wl_surface *s, wl_fixed_t x, wl_fixed_t y)
{
	(void)data;
	(void)pointer;
	(void)serial;
	(void)s;
	point(wl_fixed_to_double(x), wl_fixed_to_double(y));
}

static void
on_leave(void *data, struct wl_pointer *pointer, uint32_t serial, struct wl_surface *s)
{
	(void)data;
	(void)pointer;
	(void)serial;
	(void)s;
	bar.pressed = -1;
	point(-1, -1);
}

static void
on_motion(void *data, struct wl_pointer *pointer, uint32_t time, wl_fixed_t x, wl_fixed_t y)
{
	(void)data;
	(void)pointer;
	(void)time;
	point(wl_fixed_to_double(x), wl_fixed_to_double(y));
}

static void
on_button(void *data, struct wl_pointer *pointer, uint32_t serial, uint32_t time, uint32_t button, uint32_t state)
{
	(void)data;
	(void)pointer;
	(void)serial;
	(void)time;
	int spot = spot_at(bar.x, bar.y), pressed = bar.pressed;
	bar.pressed = button == BTN_LEFT && state == WL_POINTER_BUTTON_STATE_PRESSED ? spot : -1;
	if (button != BTN_LEFT || state == WL_POINTER_BUTTON_STATE_PRESSED || spot < 0 || spot != pressed) {
		return;
	}
	if (bar.spots[spot].turn) {
		typing_turn(bar.spots[spot].turn);
	} else {
		typing_pick(bar.spots[spot].word);
	}
}

static void
on_axis(void *data, struct wl_pointer *pointer, uint32_t time, uint32_t axis, wl_fixed_t value)
{
	(void)data;
	(void)pointer;
	(void)time;
	(void)axis;
	(void)value;
}

static const struct wl_pointer_listener pointer_events = {
    .enter = on_enter,
    .leave = on_leave,
    .motion = on_motion,
    .button = on_button,
    .axis = on_axis,
};

static void
on_capabilities(void *data, struct wl_seat *seat, uint32_t what)
{
	(void)data;
	if ((what & WL_SEAT_CAPABILITY_POINTER) && !bar.pointer) {
		bar.pointer = wl_seat_get_pointer(seat);
		wl_pointer_add_listener(bar.pointer, &pointer_events, NULL);
	} else if (!(what & WL_SEAT_CAPABILITY_POINTER) && bar.pointer) {
		wl_pointer_destroy(bar.pointer);
		bar.pointer = NULL;
		bar.x = bar.y = -1;
	}
}

static const struct wl_seat_listener seat_events = {.capabilities = on_capabilities};

/*
 * It comes and goes with the connection.
 */

bool
real_there(void)
{
	return real.grab || bar.surface;
}

void
real_connected(void)
{
	wl_seat_add_listener(typing_wl.seat, &seat_events, NULL);
}

void
real_lost(void)
{
	end_grab();
	real_left();
}

void
real_disconnected(void)
{
	real_lost();
	if (bar.pointer) {
		wl_pointer_destroy(bar.pointer);
		bar.pointer = NULL;
	}
	if (real.keys) {
		zwp_virtual_keyboard_v1_destroy(real.keys);
		real.keys = NULL;
	}
	free(real.map); // the next compositor has to get it again
	real.map = NULL;
	real.map_size = 0;
	memset(real.there, 0, sizeof(real.there));
}

/*
 * Pictures of it.
 */

static void
draw_panel(struct panel *p, cairo_t *cr)
{
	ui_region(p, "plate", UI_AREA, 0, 0, p->w, p->h);
	bar.hot = -1;
	for (int i = 0; i < bar.nspots; i++) {
		char name[32];
		snprintf(name, sizeof(name), "spot-%d", i + 1);
		ui_region(p, name, UI_BUTTON, bar.spots[i].x, 0, bar.spots[i].w, ROW);
		bar.hot = ui_hot(p, name) ? i : bar.hot;
	}
	draw_words(cr, p->w, p->h);
}

void
real_shots(const char *dir)
{
	struct panel p = {.id = "words", .kind = "keyboard", .h = ROW, .draw = draw_panel};
	place_words(bar.spots, &bar.nspots, &p.w);
	ui_shot(&p, dir, "", "spot-2", NULL);
	bar.nspots = 0;
}
