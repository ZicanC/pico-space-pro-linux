// SPDX-License-Identifier: BSL-1.0
/*
 * view - the desktop on an ordinary screen, for working on it: no headset and no runtime.
 *
 * With PSL_SPACED_VIEW=1 (and the shell, PSL_SPACED_SHELL=1) psl-spaced shows what one eye would see in a window of its
 * own, and a mouse stands for the user: where it points is what the eyes look at, its button is the pinch. The rules, the
 * panels, the applications and the pictures are those of the headset; what is missing is all that comes behind the
 * layers. The code that makes and fills swapchains is the same too: here a swapchain is a picture in memory (vw_chain).
 * When the shell points with the head, the mouse points at nothing: a button, or the wheel over something that can be
 * pulled, turns the head to where the mouse is first.
 * In place of what the cameras see there is a plain room, and in front of it what sh_surroundings() says (6.6).
 *
 *   left button             pinch; press and move: the held point stays under the mouse
 *   right button            a long pinch
 *   wheel                   a pinch that pulls what is under the mouse (not with a controller: there the button has to be
 *                           held); while a window is held, it goes away or comes near; right after the content of a window
 *                           has been pinched, the other hand pinches it as well and the two make it larger or smaller (5.6);
 *                           where there is nothing to pull, the head turns
 *   middle button and move  the head turns
 *   the keyboard            goes to the applications, as in the headset
 *
 * The mouse is read from its device (PSL_SPACED_VIEW_MOUSE=/dev/input/event...), not from the compositor: that one has the
 * virtual pointers that click in the applications, and it takes the mouse away from every window whenever the size of an
 * output changes, which is what happens all the time while a window is pulled at a corner. The compositor must leave the
 * device alone (sway: input DEVICE events disabled). Without a device the commands below are all there is.
 *
 * Commands (control socket), for scripts and for the keys of the debugging session:
 *   view                          where the mouse is and what it is
 *   view point X Y | button down|up | look YAW PITCH | zoom 1...8
 *   view zoom toggle              three times as large, turned to what the mouse is at; and back
 *   view tap NODE [REGION] [long] looks at a button, or turns the head to it, and pinches; more than one: one after the other
 *   view drag NODE REGION DX DY   pinches it and moves by so many pixels. What is moved does not go on by itself afterwards (3.2)
 *   view type hand|controller|toggle   what the mouse stands for
 *   view palm on|off|toggle       the left hand is raised, its palm towards the head (not with a controller)
 *   view eyes [off | N N N N N N] the eyes are not seen; or they are wrong by so much, as six numbers of 4.6 with blanks
 *                                 between them; nothing: they are right again, whatever the setting "eyes" says
 *   view outline on|off|toggle    edges of everything that can be pinched
 *   view where NODE [REGION]      where it is seen: X Y WIDTH HEIGHT
 *                                 REGION may also be @0 ... @3: outside of the corners of a window, where they can be
 *                                 pinched (upper left, upper right, lower ...)
 *   view idle                     OK when all of the above is done and the rules have seen it, which takes a picture. What is
 *                                 opened before that comes up in front of where the head was
 *   dump view FILE                the picture (PPM)
 *
 * Included by psl-spaced.c after shell.h.
 */
#include <linux/input.h>
#include <sys/ioctl.h>

#include "flat.h"

#define VW_HZ 60
#define VW_EYES FL_EYES     // m above the floor
#define VW_UP 29.5          // degrees from the horizon to the upper edge: the notifications and the lessons are there
#define VW_DOWN 48.0        // and to the lower one: the keyboard
#define VW_OPEN 0.06        // m between the finger tips
#define VW_CLOSED 0.005
#define VW_LONG 0.9         // s, longer than a long pinch
#define VW_REST 0.13        // s the eyes rest on something before the fingers close (4.2)
#define VW_LOOK 0.5         // the same for a point that is there to be looked at (4.6): the rules take what came long before
#define VW_PINCH 0.05       // s a pinch takes at least, and the pause after it
#define VW_SLOW 0.5         // m/s: what is let go when it is still faster might go on by itself (3.2)
#define VW_WHEEL_REST 0.12  // s without a step of the wheel: the pinch it makes ends
#define VW_LEAST 0.02       // m the hand goes at least for a step of the wheel
#define VW_STEP 0.0155      // m the hand goes for what it holds to begin to move: just enough (4.4)
#define VW_NOTCH_DP 60.0    // so far goes the content with one step of the wheel
#define VW_NOTCH_DEG 3.0    // so far turns the head
#define VW_NOTCH_M 0.1      // so far goes a window that is held
#define VW_APART 0.45       // m between two hands at the beginning
#define VW_ZOOMS 10         // steps larger or smaller: then they are as far apart or as near as counts (5.6)
#define VW_STILL 0.3        // s the wheel has to have stood still, or it is not meant for what the button holds: that of a touch
                            // pad runs on for a while
#define VW_CLICK 0.1        // s after which it is no click any more
#define VW_RING 9           // pixels
#define VW_BUFFERS 3
#define VW_ACTS 32
#define VW_EVENTS 256

struct vw_buffer
{
	struct wl_buffer *wl;
	uint32_t *px;
	size_t size;
	int w, h;
	bool busy;
	struct fl_rect old; // what is not as in the picture
};

enum vw_what { VW_MOVE, VW_BUTTON, VW_WHEEL };

struct vw_event // what the mouse has done
{
	enum vw_what what;
	double t;     // when, by the clock of the mouse
	double first; // when that has begun, if it is several steps of the wheel
	double x, y;  // where it is now
	int button;
	bool down;
	int right, up; // steps of the wheel
};

struct vw_act // something a script wants: go somewhere, then use the button
{
	double time;  // s it takes
	bool go, turn; // turn: the head, x and y are its yaw and pitch
	double x, y;
	int button;   // 0 up, 1 down, -1: as it is
	double begin; // -1: not begun
	double x0, y0;
};

static struct
{
	// wayland
	struct wl_compositor *compositor;
	struct xdg_wm_base *wm;
	struct wl_surface *surface;
	struct xdg_surface *xdg;
	struct xdg_toplevel *top;
	struct wl_callback *wait; // the compositor has not shown the last picture yet
	struct vw_buffer buffers[VW_BUFFERS];
	int w, h;
	bool configured;

	struct fl fl;
	struct fl_rect fresh; // changed since the last picture that was handed over
	struct fl_rect ring;  // where the ring was drawn in it
	bool outline;

	int mouse_fd;
	double mouse_retry;
	bool mouse_missed;
	bool mouse_lost; // events of it
	bool mouse_says; // where it is, not how far it has gone
	struct input_absinfo axis[2];
	double at[2];  // where it is
	double off[2]; // and that is so far away from what it points at, because the head has turned to that. What it does waits:
	struct vw_event events[VW_EVENTS];
	int nevents;
	double moved_t, button_t; // when the last of them came through

	// what the mouse does
	double x, y;       // pixels
	double yaw, pitch; // degrees, of the head
	double zoom;       // 1: all that can be seen without turning the head; 2: half as much
	double back[2];    // where the head looked before "zoom toggle"
	bool down, long_down, turning;
	double long_until;      // the pinch of the right button lasts until then
	double long_x, long_y;  // where it began
	double wheel_x, wheel_y, wheel_t; // dp the wheel has pulled, and when it did last
	bool wheel, wheel_up;             // it turns, upwards
	bool pulls, turns;                // what is under the mouse, or the head
	double pressed, turned;           // when the left button went down, and when the wheel turned last, by the clock of the mouse
	bool still;                       // it had stood still before it began to turn: this is meant for what the button holds
	double steps;                     // so many since then
	int second;                       // frames since the other hand has come to hold the content as well, 0: it has not
	bool controller;
	bool palm;
	bool blind;       // the eyes are not seen
	double wrong[6];  // how wrong they are
	double aim[3]; // where the hand and the ray of the controller go: to the mouse, but not while the right button rests
	double t;      // of the last frame
	bool closed;   // the fingers were closed in it
	bool left;     // they are those of the raised left hand, at its button

	// the hand that holds something
	bool holds;
	double from[3]; // where the mouse pointed when it began

	struct vw_act acts[VW_ACTS];
	int nacts;
	bool told; // by a command, since the last frame
	int64_t next_ns;
} vw = {.x = -1, .zoom = 1, .mouse_fd = -1};

/*
 * Swapchains: pictures in memory.
 */

static struct fl_image *
vw_chain(XrSwapchain handle)
{
	return (struct fl_image *)(void *)handle;
}

static XrResult
vw_chain_make(uint32_t w, uint32_t h, XrSwapchain *out)
{
	struct fl_image *c = calloc(1, sizeof(*c));
	uint32_t *px = c ? calloc((size_t)w * h, 4) : NULL;
	if (!px) {
		free(c);
		return XR_ERROR_OUT_OF_MEMORY;
	}
	*c = (struct fl_image){.px = px, .w = (int)w, .h = (int)h};
	*out = (XrSwapchain)(void *)c;
	return XR_SUCCESS;
}

static void
vw_chain_free(XrSwapchain handle)
{
	free(vw_chain(handle)->px);
	free(vw_chain(handle));
}

// The pictures of windows always come as a whole: only what is different in them counts as changed.
static void
vw_chain_write(XrSwapchain handle, const struct staging *st, const VkBufferImageCopy *region)
{
	struct fl_image *c = vw_chain(handle);
	int x0 = region->imageOffset.x, y0 = region->imageOffset.y, w = (int)region->imageExtent.width, h = (int)region->imageExtent.height;
	const uint32_t *s = (const uint32_t *)(const void *)st->map;
	struct fl_rect change = {0};
	for (int y = y0; y < y0 + h; y++, s += w) {
		uint32_t *d = c->px + (size_t)y * (size_t)c->w + x0;
		if (!memcmp(d, s, (size_t)w * 4)) {
			continue;
		}
		int a = 0, b = w;
		while (d[a] == s[a]) {
			a++;
		}
		while (d[b - 1] == s[b - 1]) {
			b--;
		}
		memcpy(d + a, s + a, (size_t)(b - a) * 4);
		change = fl_union(change, (struct fl_rect){x0 + a, y, x0 + b, y + 1});
	}
	c->change = fl_union(c->change, change);
	c->serial++;
}

/*
 * The mouse.
 */

static void
vw_turn(double yaw, double pitch)
{
	vw.yaw = remainder(yaw, 360);
	vw.pitch = fmin(fmax(pitch, -85), 85);
}

// Where the head looks, in the picture.
static void
vw_middle(double *x, double *y)
{
	*x = vw.fl.w / 2.0;
	*y = vw.fl.h * tan(VW_UP * M_PI / 180) / (tan(VW_UP * M_PI / 180) + tan(VW_DOWN * M_PI / 180));
}

// Whether the rules go by the head, not by the eyes.
static bool
vw_by_head(void)
{
	return sh.core.pointer == SC_BY_HEAD;
}

static void
vw_mouse_to(double x, double y)
{
	x = fmin(fmax(x + vw.off[0], 0), vw.fl.w - 1);
	y = fmin(fmax(y + vw.off[1], 0), vw.fl.h - 1);
	if (vw.turning) { // the room follows the mouse
		vw_turn(vw.yaw + (x - vw.x) / vw.fl.f * 180 / M_PI, vw.pitch + (y - vw.y) / vw.fl.f * 180 / M_PI);
	}
	vw.x = x;
	vw.y = y;
}

static void
vw_mouse_button(const struct vw_event *e)
{
	if (e->button == BTN_LEFT) {
		vw.down = e->down;
		vw.wheel = vw.pulls = vw.turns = false; // it has turned for what was held, not for what is under the mouse now
		vw.steps = 0;
		vw.pressed = e->t;
		vw.still = e->t > vw.turned + VW_STILL;
	} else if (e->button == BTN_RIGHT && !(e->down && vw.t < vw.long_until)) { // else it is still the same long pinch
		vw.long_down = e->down;
		if (e->down) {
			vw.long_until = sh_seconds() + VW_LONG;
			vw.long_x = vw.x;
			vw.long_y = vw.y;
		}
	} else if (e->button == BTN_MIDDLE) {
		vw.turning = e->down;
	}
}

static void
vw_mouse_event(struct vw_event e)
{
	struct vw_event *last = vw.nevents ? &vw.events[vw.nevents - 1] : NULL;
	e.first = e.t;
	if (last && last->what == e.what && e.what != VW_BUTTON && !(e.what == VW_WHEEL && e.t > last->t + VW_STILL)) { // more of the same
		e.first = last->first;
		e.right += last->right;
		e.up += last->up;
		*last = e;
		return;
	}
	if (vw.nevents == VW_EVENTS) { // so much never waits. If it does the oldest that is no button has to go, not a button
		int i = 0;
		while (i < VW_EVENTS - 1 && vw.events[i].what == VW_BUTTON) {
			i++;
		}
		memmove(&vw.events[i], &vw.events[i + 1], sizeof(vw.events[0]) * (size_t)(VW_EVENTS - 1 - i));
		vw.nevents--;
	}
	vw.events[vw.nevents++] = e;
}

// Whether the button that is down has come up again so soon that this is a click. In a click the wheel does not count.
static bool
vw_clicks(void)
{
	for (int i = 0; vw.down && !sh.core.press.is_move && i < vw.nevents; i++) {
		const struct vw_event *e = &vw.events[i];
		if (e->what == VW_BUTTON && e->button == BTN_LEFT) {
			return e->t <= vw.pressed + VW_CLICK;
		}
	}
	return false;
}

static void
vw_mouse_wheel(const struct vw_event *e, double t)
{
	if (!vw.wheel) {
		vw.wheel_x = vw.wheel_y = 0;
	}
	vw.still = vw.still || e->first > vw.turned + VW_STILL;
	vw.turned = e->t;
	if (vw.down && sh.core.press.active) {
		if (e->up == 0) {
			return; // to a side is neither nearer nor farther, neither larger nor smaller
		}
		vw.steps += vw.still && !vw_clicks() ? e->up : 0;
	} else {
		vw.wheel_x -= e->right * VW_NOTCH_DP; // the content goes against the wheel
		vw.wheel_y += e->up * VW_NOTCH_DP;
	}
	vw.wheel_up = e->up > 0;
	vw.wheel = true;
	vw.wheel_t = t;
}

// Whether a hand holds something that goes with it.
static bool
vw_holding(void)
{
	const struct sc_press *press = &sh.core.press;
	return press->active && press->by != SC_BY_CTRL_LEFT && press->by != SC_BY_CTRL_RIGHT && press->gain > 0;
}

// Whether that is the content of a window, which the other hand can hold as well (5.6).
static bool
vw_by_two(void)
{
	const struct sc_press *press = &sh.core.press;
	return vw_holding() && !vw.palm && sh_is_window(press->node) && press->target < 0 && press->corner < 0;
}

// Whether the fingers are closed for something that ends by itself: the wheel, or the long pinch of the right button. They
// have to be open in one frame before they can close again.
static bool
vw_mouse_busy(void)
{
	return vw.wheel || vw.t < vw.long_until || (vw.closed && !vw.down && !vw.long_down);
}

// Whether a step of the wheel has not come to the rules yet, however long a picture takes. It may not be decided what it does, because
// something else is still lit. A pull takes three pictures: the hand closes in the first one, begins to move in the second one, or it
// would be a click, and goes the way in the third one: that counts from where it has begun (4.4). And the other hand comes when the
// button has been down for a moment, and closes in the picture after that (5.6).
static bool
vw_wheel_waits(void)
{
	const struct sc_press *press = &sh.core.press;
	if (vw.down) {
		return vw_holding() && (!vw.holds || (vw.steps != 0 && vw_by_two() && vw.second < 2));
	}
	if (!vw.pulls) {
		return !vw.turns && !press->active && (vw.wheel_x != 0 || vw.wheel_y != 0);
	}
	bool there = !press->is_drag || press->x != press->x1 || press->y != press->y1;
	return vw_holding() && (!vw.holds || (!there && (vw.wheel_x != 0 || vw.wheel_y != 0)));
}

static double
vw_rest(void)
{
	return sh.core.measuring && sh.core.dot_waits ? VW_LOOK : VW_REST;
}

// Whether the user is not yet ready for a button.
static bool
vw_mouse_early(const struct vw_event *e, double t)
{
	const struct sc_press *press = &sh.core.press;
	if (t < vw.button_t + VW_PINCH || t <= vw.moved_t) { // what is held goes to where the mouse is before it is let go
		return true;
	}
	if (!e->down && press->active && (press->is_move || press->is_drag || press->is_resize) &&
	    (sh.core.t <= press->sent_t || hypot(hypot(press->speed[0], press->speed[1]), press->speed[2]) > VW_SLOW)) {
		return true; // it has only just begun to move (4.4), or is still on its way to where the mouse is
	}
	if (!e->down && e->button == BTN_LEFT && vw.wheel && vw_holding() &&
	    ((t <= vw.wheel_t && (vw.steps != 0 || press->is_move || vw.second)) ||
	     (vw.steps != 0 && (press->target >= 0 ? !press->is_move : vw_by_two() && vw.second < 3)))) {
		return true; // the rules have not seen yet that the wheel has turned, or that it has turned all the way back
	}
	if (!e->down || e->button == BTN_MIDDLE) {
		return false;
	}
	// The right button again at the same place is still the same long pinch.
	bool again = e->button == BTN_RIGHT && vw.t < vw.long_until && hypot(vw.x - vw.long_x, vw.y - vw.long_y) < VW_RING;
	return t < vw.moved_t + vw_rest() || (vw_mouse_busy() && !again);
}

// Whether this point of a node can be pulled.
static bool
vw_pulls(int n, int corner, double x, double y)
{
	if (n < 0 || sh_is_window(n)) {
		return n >= 0 && corner < 0;
	}
	const struct sc_node *node = &sh.core.nodes[n];
	for (int i = 0; i < node->nregions; i++) {
		const struct sc_region *r = &node->regions[i];
		if (r->kind == SC_R_SCROLL && x >= r->x && y >= r->y && x < r->x + r->w && y < r->y + r->h) {
			return true;
		}
	}
	return false;
}

// The same for what is under the mouse.
static bool
vw_pulls_here(void)
{
	double d[3], x, y;
	int region, corner;
	fl_ray(&vw.fl, vw.x, vw.y, d);
	int n = sc_pick(&sh.core, vw.fl.eye.p, d, &region, &corner, &x, &y);
	return vw_pulls(n, corner, x, y);
}

// Whether the mouse is at the button of the raised hand. The rays of the shell go through it: there the hand is enough.
static bool
vw_at_palm(const double o[3], const double d[3])
{
	int n = sc_node_kind(&sh.core, SC_PALM);
	if (!vw.palm || n < 0 || !sh.core.nodes[n].visible) {
		return false;
	}
	const struct sc_node *node = &sh.core.nodes[n];
	struct sc_pose pose;
	double mpdp, x, y;
	sc_node_drawn(&sh.core, n, &pose, &mpdp);
	return sc_ray(o, d, &pose, mpdp, node->w_dp, node->h_dp, &x, &y) >= 0 && x >= 0 && y >= 0 && x < node->w_dp && y < node->h_dp;
}

// Turns the head to what is under the mouse. false: there is no need for it
static bool
vw_face(double t)
{
	double x, y, d[3];
	vw_middle(&x, &y);
	if (!vw_by_head() || vw_holding() || vw_mouse_busy() || hypot(vw.x - x, vw.y - y) < VW_RING) {
		return false;
	}
	fl_ray(&vw.fl, vw.x, vw.y, d);
	if (vw_at_palm(vw.fl.eye.p, d)) {
		return false;
	}
	vw_turn(atan2(-d[0], -d[2]) * 180 / M_PI, asin(fmin(fmax(d[1], -1), 1)) * 180 / M_PI);
	if (vw.mouse_says) { // until the button is up it goes on from here
		vw.off[0] = x - vw.at[0];
		vw.off[1] = y - vw.at[1];
	} else {
		vw.at[0] = x;
		vw.at[1] = y;
	}
	vw.x = x;
	vw.y = y;
	vw.moved_t = t;
	return true;
}

// A mouse is quicker than eyes and fingers: it clicks as soon as it stands, and a click on a touch pad is over before the
// next picture. So all it does waits until the user it stands for could have done what came before.
static void
vw_mouse_step(double t)
{
	int n = 0;
	vw.steps = vw.down && !vw_clicks() ? vw.steps : 0;
	for (bool pressed = false; n < vw.nevents && !pressed; n++) {
		const struct vw_event *e = &vw.events[n];
		if (e->what == VW_MOVE) {
			if ((vw_holding() && !vw.holds && !vw.controller) || (vw.wheel && vw_wheel_waits())) {
				break; // the fingers have only just closed: vw_hand() has to see where the mouse was then. And the wheel is for that place
			}
			if (!vw.down && !vw.long_down) {
				vw.off[0] = vw.off[1] = 0;
			}
			double x = vw.x, y = vw.y;
			vw_mouse_to(e->x, e->y);
			vw.moved_t = x != vw.x || y != vw.y ? t : vw.moved_t;
		} else if (e->what == VW_WHEEL) {
			if (!vw.wheel && !vw.down && (vw_mouse_busy() || (vw_pulls_here() && vw_face(t)))) {
				break;
			}
			vw_mouse_wheel(e, t);
		} else {
			if (vw_mouse_early(e, t) || (e->down && e->button != BTN_MIDDLE && vw_face(t))) {
				break;
			}
			vw_mouse_button(e);
			vw.button_t = t;
			pressed = e->down; // where the mouse was; where it has gone since is for the next frame
		}
	}
	memmove(vw.events, vw.events + n, sizeof(vw.events[0]) * (size_t)(vw.nevents - n));
	vw.nevents -= n;
}

static void
vw_mouse_axis(int i, int value) // of a mouse that says where it is
{
	const struct input_absinfo *a = &vw.axis[i];
	vw.at[i] = ((double)value - a->minimum) / ((double)a->maximum - a->minimum + 1) * (i ? vw.fl.h : vw.fl.w);
}

static bool
vw_mouse_held(int button) // once all that waits has been done
{
	for (int i = vw.nevents - 1; i >= 0; i--) {
		if (vw.events[i].what == VW_BUTTON && vw.events[i].button == button) {
			return vw.events[i].down;
		}
	}
	return button == BTN_LEFT ? vw.down : button == BTN_RIGHT ? vw.long_down : vw.turning;
}

// The device is asked where the mouse is, because it says so only when it moves, and if some of its events are missing which
// buttons are held.
static void
vw_mouse_ask(bool buttons, double when)
{
	for (int i = 0; i < 2; i++) {
		struct input_absinfo *a = &vw.axis[i];
		if (ioctl(vw.mouse_fd, EVIOCGABS(i ? ABS_Y : ABS_X), a) != 0 || a->maximum <= a->minimum) {
			*a = (struct input_absinfo){.maximum = 0x7fff};
		}
	}
	if (vw.axis[0].value > vw.axis[0].minimum || vw.axis[1].value > vw.axis[1].minimum) { // else it has not said anything yet
		vw_mouse_axis(0, vw.axis[0].value);
		vw_mouse_axis(1, vw.axis[1].value);
		vw_mouse_event((struct vw_event){.what = VW_MOVE, .x = vw.at[0], .y = vw.at[1]});
	}
	unsigned char held[KEY_MAX / 8 + 1] = {0};
	if (buttons && ioctl(vw.mouse_fd, EVIOCGKEY(sizeof(held)), held) < 0) {
		memset(held, 0, sizeof(held));
	}
	for (int button = BTN_LEFT; buttons && button <= BTN_MIDDLE; button++) {
		bool down = held[button / 8] >> button % 8 & 1;
		if (down != vw_mouse_held(button)) {
			vw_mouse_event((struct vw_event){.what = VW_BUTTON, .t = when, .button = button, .down = down});
		}
	}
}

static void
vw_mouse_open(double t)
{
	const char *path = getenv("PSL_SPACED_VIEW_MOUSE");
	if (!path || !path[0] || t < vw.mouse_retry) {
		return;
	}
	vw.mouse_retry = t + 1;
	vw.mouse_fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
	if (vw.mouse_fd < 0) {
		if (!vw.mouse_missed) {
			logmsg("view: no mouse: %s: %s", path, strerror(errno));
			vw.mouse_missed = true;
		}
		return;
	}
	vw.mouse_missed = false;
	vw.mouse_lost = false;
	int clock = CLOCK_MONOTONIC;
	ioctl(vw.mouse_fd, EVIOCSCLOCKID, &clock); // the other one can be set back
	vw_mouse_ask(false, 0);
	logmsg("view: the mouse is %s", path);
}

static void
vw_mouse_read(double t)
{
	struct input_event e;
	ssize_t n;
	if (vw.mouse_fd < 0) {
		vw_mouse_open(t);
	}
	while (vw.mouse_fd >= 0 && (n = read(vw.mouse_fd, &e, sizeof(e))) != 0) {
		if (n < 0 && errno != EAGAIN && errno != EINTR) { // it has been pulled out
			close(vw.mouse_fd);
			vw.mouse_fd = -1;
			vw.nevents = 0;
			vw.down = vw.long_down = vw.turning = false;
		}
		if (n != (ssize_t)sizeof(e)) {
			return;
		}
		const double when = (double)e.input_event_sec + (double)e.input_event_usec / 1e6;
		if (e.type == EV_SYN && e.code == SYN_DROPPED) { // we were too slow: what comes up to the next SYN_REPORT is a remainder
			vw.mouse_lost = true;
		} else if (vw.mouse_lost && e.type == EV_SYN && e.code == SYN_REPORT) {
			vw.mouse_lost = false;
			vw_mouse_ask(true, when);
		}
		if (vw.mouse_lost || e.type == EV_SYN) {
			continue;
		}
		int i = e.code == ABS_Y; // REL_Y and ABS_Y are the same number
		double size = i ? vw.fl.h : vw.fl.w;
		if (e.type == EV_ABS && (e.code == ABS_X || e.code == ABS_Y)) {
			vw.mouse_says = true;
			vw_mouse_axis(i, e.value);
		} else if (e.type == EV_REL && (e.code == REL_X || e.code == REL_Y)) {
			vw.at[i] += e.value;
		} else if (e.type == EV_REL && (e.code == REL_WHEEL || e.code == REL_HWHEEL)) {
			bool up = e.code == REL_WHEEL;
			vw_mouse_event((struct vw_event){.what = VW_WHEEL, .t = when, .right = up ? 0 : e.value, .up = up ? e.value : 0});
			continue;
		} else if (e.type == EV_KEY && e.value < 2) {
			vw_mouse_event((struct vw_event){.what = VW_BUTTON, .t = when, .button = e.code, .down = e.value});
			continue;
		} else {
			continue;
		}
		vw.at[i] = fmin(fmax(vw.at[i], 0), size - 1);
		vw_mouse_event((struct vw_event){.what = VW_MOVE, .x = vw.at[0], .y = vw.at[1]});
	}
}

/*
 * The window.
 */

static void
vw_ping(void *data, struct xdg_wm_base *wm, uint32_t serial)
{
	(void)data;
	xdg_wm_base_pong(wm, serial);
}

static const struct xdg_wm_base_listener vw_wm_listener = {.ping = vw_ping};

static void
vw_global(struct wl_registry *registry, uint32_t name, const char *interface, uint32_t version)
{
	if (!strcmp(interface, wl_compositor_interface.name) && version >= 4) {
		vw.compositor = wl_registry_bind(registry, name, &wl_compositor_interface, 4);
	} else if (!strcmp(interface, xdg_wm_base_interface.name)) {
		vw.wm = wl_registry_bind(registry, name, &xdg_wm_base_interface, 1);
		xdg_wm_base_add_listener(vw.wm, &vw_wm_listener, NULL);
	}
}

// The eye: where the head looks, and how much of the room it sees.
static void
vw_look(void)
{
	double q[4];
	struct fl_eye eye = {.p = {0, VW_EYES, 0}, .up = tan(VW_UP * M_PI / 180) / vw.zoom, .down = tan(VW_DOWN * M_PI / 180) / vw.zoom};
	quat_from_yaw_pitch(vw.yaw, vw.pitch, q);
	memcpy(eye.q, q, sizeof(eye.q));
	fl_look(&vw.fl, &eye);
	g.head = (XrPosef){.orientation = {(float)q[0], (float)q[1], (float)q[2], (float)q[3]}, .position = {0, (float)VW_EYES, 0}};
	g.head_valid = true;
}

static void
vw_size(int w, int h)
{
	if (w == vw.fl.w && h == vw.fl.h) {
		return;
	}
	double fx = vw.fl.w ? (double)w / vw.fl.w : 1, fy = vw.fl.h ? (double)h / vw.fl.h : 1;
	if (!fl_size(&vw.fl, w, h)) {
		DIE("view: no memory for %dx%d pixels", w, h);
	}
	if (vw.x < 0) { // the middle of the desktop, until a mouse comes
		vw_middle(&vw.x, &vw.y);
		vw.at[0] = vw.x;
		vw.at[1] = vw.y;
	} else { // the same place on the screen
		vw.at[0] *= fx;
		vw.at[1] *= fy;
		vw.x *= fx;
		vw.y *= fy;
	}
	for (int i = 0; i < VW_BUFFERS; i++) {
		vw.buffers[i].old = (struct fl_rect){0, 0, w, h};
	}
	vw.fresh = (struct fl_rect){0, 0, w, h};
	vw_look();
	logmsg("view: %dx%d pixels, %.1f per degree", w, h, vw.fl.f * M_PI / 180);
}

static void
vw_configure(void *data, struct xdg_surface *s, uint32_t serial)
{
	(void)data;
	xdg_surface_ack_configure(s, serial);
	vw.configured = true;
	vw_size(vw.w, vw.h);
}

static const struct xdg_surface_listener vw_xdg_listener = {.configure = vw_configure};

static void
vw_top_configure(void *data, struct xdg_toplevel *t, int32_t w, int32_t h, struct wl_array *states)
{
	(void)data, (void)t, (void)states;
	if (w > 0 && h > 0) {
		vw.w = w;
		vw.h = h;
	}
}

static void
vw_top_close(void *data, struct xdg_toplevel *t)
{
	(void)data, (void)t;
	g_stop = 1;
}

static const struct xdg_toplevel_listener vw_top_listener = {.configure = vw_top_configure, .close = vw_top_close};

static void
vw_buffer_release(void *data, struct wl_buffer *wl)
{
	(void)wl;
	((struct vw_buffer *)data)->busy = false;
}

static const struct wl_buffer_listener vw_buffer_listener = {.release = vw_buffer_release};

static struct vw_buffer *
vw_buffer_get(void) // NULL: none is free
{
	struct vw_buffer *b = NULL;
	for (int i = 0; i < VW_BUFFERS && !b; i++) {
		b = vw.buffers[i].busy ? NULL : &vw.buffers[i];
	}
	if (!b || (b->wl && b->w == vw.fl.w && b->h == vw.fl.h)) {
		return b;
	}
	if (b->wl) {
		wl_buffer_destroy(b->wl);
		munmap(b->px, b->size);
	}
	*b = (struct vw_buffer){.w = vw.fl.w, .h = vw.fl.h, .size = (size_t)vw.fl.w * (size_t)vw.fl.h * 4, .old = {0, 0, vw.fl.w, vw.fl.h}};
	int fd = memfd_create("psl-view", MFD_CLOEXEC);
	if (fd < 0 || ftruncate(fd, (off_t)b->size) != 0 ||
	    (b->px = mmap(NULL, b->size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0)) == MAP_FAILED) {
		DIE("view: no shared memory: %s", strerror(errno));
	}
	struct wl_shm_pool *pool = wl_shm_create_pool(g.shm, fd, (int32_t)b->size);
	b->wl = wl_shm_pool_create_buffer(pool, 0, b->w, b->h, b->w * 4, WL_SHM_FORMAT_XRGB8888);
	wl_buffer_add_listener(b->wl, &vw_buffer_listener, b);
	wl_shm_pool_destroy(pool);
	close(fd);
	return b;
}

static void
vw_start(void)
{
	vw.w = 1280;
	vw.h = 800;
	g.format_bgra = true;
	g.blend_mode = XR_ENVIRONMENT_BLEND_MODE_ALPHA_BLEND; // the room is a picture behind everything
	g.room_space_name = "stage";
	g.stage_space = (XrSpace)(void *)&vw.fl; // only their names count
	g.view_space = (XrSpace)(void *)&vw.fl.eye;
	snprintf(g.runtime_name, sizeof(g.runtime_name), "none");
	snprintf(g.system_name, sizeof(g.system_name), "a view on the screen");
}

// Instead of xr_init(): there is a compositor, so there is all that is needed.
static void
vw_open(void)
{
	if (!vw.compositor || !vw.wm) {
		DIE("view: the compositor lacks wl_compositor 4 or xdg_wm_base");
	}
	vw.surface = wl_compositor_create_surface(vw.compositor);
	vw.xdg = xdg_wm_base_get_xdg_surface(vw.wm, vw.surface);
	xdg_surface_add_listener(vw.xdg, &vw_xdg_listener, NULL);
	vw.top = xdg_surface_get_toplevel(vw.xdg);
	xdg_toplevel_add_listener(vw.top, &vw_top_listener, NULL);
	// The name the pictures of a runtime have: the compositor gives this one the same place, the whole screen.
	xdg_toplevel_set_app_id(vw.top, "openxr");
	xdg_toplevel_set_title(vw.top, "PSL view");
	wl_surface_commit(vw.surface);
	g.xr_ready = g.session_running = true;
	sh.core.cfg.gaze_s = 0;    // a mouse does not tremble as eyes do
	sh.core.cfg.touch = false; // and its hand, which is somewhere, reaches for nothing
	sh.exact = true;
	sh_xr_ready();
	logmsg("view: the desktop is shown on the screen, without a runtime");
}

/*
 * What the user does, from what the mouse does.
 */

static double
vw_dot(const double a[3], const double b[3])
{
	return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

static double
vw_far(const double p[3]) // how far away from the eye
{
	const double *eye = vw.fl.eye.p, to[3] = {p[0] - eye[0], p[1] - eye[1], p[2] - eye[2]};
	return sqrt(vw_dot(to, to));
}

// Where a ray meets the plane of a node, else the point on it that is as far away as far.
static void
vw_meet(const double o[3], const double d[3], const struct sc_pose *plane, double far, double out[3])
{
	const double z[3] = {0, 0, 1};
	double n[3], to[3] = {plane->p[0] - o[0], plane->p[1] - o[1], plane->p[2] - o[2]};
	sc_qrot(plane->q, z, n);
	double down = vw_dot(d, n), t = down < -0.05 ? vw_dot(to, n) / down : far;
	t = t > 0 && t < 4 * far ? t : far;
	for (int i = 0; i < 3; i++) {
		out[i] = o[i] + t * d[i];
	}
}

// What a script has asked for.
static void
vw_act_step(double t)
{
	while (vw.nacts > 0) {
		struct vw_act *a = &vw.acts[0];
		if (a->begin < 0) {
			a->begin = t;
			a->x0 = vw.x;
			a->y0 = vw.y;
		}
		double k = a->time > 0 ? fmin((t - a->begin) / a->time, 1) : 1;
		if (a->turn) {
			vw_turn(a->x, a->y);
		} else if (a->go) {
			vw.x = a->x0 + k * (a->x - a->x0);
			vw.y = a->y0 + k * (a->y - a->y0);
		}
		if (k < 1) {
			return;
		}
		if (a->button >= 0) {
			vw.down = a->button;
		}
		memmove(a, a + 1, sizeof(*a) * (size_t)--vw.nacts);
	}
}

static bool
vw_act_add(double time, bool go, double x, double y, int button)
{
	if (vw.nacts >= VW_ACTS) {
		return false;
	}
	vw.acts[vw.nacts++] = (struct vw_act){.time = time, .go = go, .x = x, .y = y, .button = button, .begin = -1};
	return true;
}

// Looks at a point of the picture and pinches it. By the head: that is turned there, and *x, *y are where it is in the picture then.
static bool
vw_act_pinch(double *x, double *y)
{
	bool ok = true;
	if (vw_by_head()) {
		double d[3];
		fl_ray(&vw.fl, *x, *y, d);
		ok = vw_act_add(0, false, atan2(-d[0], -d[2]) * 180 / M_PI, asin(fmin(fmax(d[1], -1), 1)) * 180 / M_PI, -1);
		vw.acts[vw.nacts - 1].turn = true;
		vw_middle(x, y);
	}
	return ok && vw_act_add(0, true, *x, *y, -1) && vw_act_add(vw_rest(), false, 0, 0, 1);
}

// The right hand: at rest beside the body, which is turned to where the mouse is. When it holds something it goes as far as the held
// point has to go to stay under the mouse, or as far as the wheel pulls it.
static void
vw_hand(const double d[3], bool wheel, double p[3])
{
	static const double rest[3] = {0.20, -0.24, -0.42};
	const struct sc_press *press = &sh.core.press;
	double q[4], r[3], at[3], by[3] = {0}, push = 0;
	quat_from_yaw_pitch(atan2(-d[0], -d[2]) * 180 / M_PI, 0, q);
	quat_rotate(q, rest, r);
	bool holds = vw_holding();
	if (holds && wheel) {
		const double x[3] = {1, 0, 0}, y[3] = {0, 1, 0};
		double right[3], up[3], dx = vw.wheel_x, dy = vw.wheel_y;
		sc_qrot(press->pose0.q, x, right);
		sc_qrot(press->pose0.q, y, up);
		if (!sh_is_window(press->node) && dx == 0) {
			dx = dy; // the library is pulled to the side, lists up and down: each takes what it can use
		}
		// Never so little that the pinch would count as a click. After that also back to where it began, when the wheel turns back.
		double least = press->is_drag ? 0 : VW_LEAST * press->gain / press->mpdp0, way = hypot(dx, dy);
		dy = way > 0 ? dy * fmax(1, least / way) : least;
		dx = way > 0 ? dx * fmax(1, least / way) : 0;
		for (int i = 0; i < 3; i++) {
			by[i] = press->mpdp0 * (dx * right[i] - dy * up[i]);
		}
	} else if (holds) {
		const double *eye = vw.fl.eye.p, far = vw_far(press->point0);
		if (press->target < 0) {
			vw_meet(eye, d, &press->pose0, far, at);
		} else {
			for (int i = 0; i < 3; i++) {
				at[i] = eye[i] + far * d[i];
			}
			bool click = !press->is_move && vw.t <= vw.button_t + VW_CLICK; // it may still become one
			vw.steps = fmax(vw.steps, (0.1 - far) / VW_NOTCH_M); // nearer would be behind the eye
			push = click ? 0 : vw.steps * VW_NOTCH_M;
		}
		if (!vw.holds) {
			memcpy(vw.from, at, sizeof(at));
		}
		for (int i = 0; i < 3; i++) {
			by[i] = at[i] + push * d[i] - vw.from[i];
		}
	}
	vw.holds = holds;
	struct sc_pose head;
	double neck[3];
	memcpy(head.p, vw.fl.eye.p, sizeof(head.p));
	memcpy(head.q, vw.fl.eye.q, sizeof(head.q));
	sc_neck(&head, neck);
	if (holds && press->target >= 0) { // 3.2
		for (int i = 0; i < 3; i++) {
			at[i] = press->point0[i] + by[i];
			neck[i] += press->hand0[i];
		}
		double far = vw_far(at);
		sc_hand_to(&sh.core, at, p);
		if (press->is_move) {
			vw.steps += (vw_far(at) - far) / VW_NOTCH_M; // what it could not go is forgotten (3.2), or it would leave the mouse
			return;
		}
		// It begins with a small step, however fast the mouse is and however little the wheel has turned: that does not count (4.4).
		const double way[3] = {p[0] - neck[0], p[1] - neck[1], p[2] - neck[2]};
		double part = VW_STEP / fmax(sqrt(vw_dot(way, way)), 1e-9);
		part = push != 0 ? part : fmin(1, part);
		for (int i = 0; i < 3; i++) {
			p[i] = neck[i] + part * way[i];
		}
		return;
	}
	if (holds) { // what makes the held point go so far (4.4)
		for (int i = 0; i < 3; i++) {
			p[i] = neck[i] + press->hand0[i] + (by[i] - neck[i] + press->neck0[i]) / press->gain;
		}
		return;
	}
	for (int i = 0; i < 3; i++) {
		p[i] = vw.fl.eye.p[i] + r[i];
	}
}

// Where the ray of the controller goes: through what is under the mouse, d. The first bit of a movement does not count (4.4), but what
// is moved has to be under the mouse all the same. So the ray begins with a small step, however fast the mouse is, and is ahead of it
// by that step afterwards.
static void
vw_ray(const double d[3], double out[3])
{
	const struct sc_press *press = &sh.core.press;
	const double *eye = vw.fl.eye.p, far = fmax(press->ray_len, 0.05);
	memcpy(out, d, 3 * sizeof(*out));
	if (!press->active || press->by != SC_BY_CTRL_RIGHT || press->is_drag || press->dead) {
		return;
	}
	if (press->is_move) {
		for (int i = 0; i < 3; i++) {
			out[i] = far * d[i] + press->by0[i];
		}
	} else if (press->is_resize) {
		const double x[3] = {1, 0, 0}, y[3] = {0, 1, 0}, dx = press->x1 - press->x0, dy = press->y1 - press->y0;
		double at[3], right[3], up[3];
		vw_meet(eye, d, &press->pose0, far, at);
		sc_qrot(press->pose0.q, x, right);
		sc_qrot(press->pose0.q, y, up);
		for (int i = 0; i < 3; i++) {
			out[i] = at[i] - eye[i] + press->mpdp0 * (dx * right[i] - dy * up[i]);
		}
	} else {
		const double *p = press->point0, from[3] = {p[0] - eye[0], p[1] - eye[1], p[2] - eye[2]}, begin = sqrt(vw_dot(from, from));
		double across[3], ahead = vw_dot(from, d) / begin, step = 2 * asin(fmin(0.0051 * fmax(1, 1 / far), 1)); // just enough to move
		for (int i = 0; i < 3; i++) {
			across[i] = d[i] - ahead * from[i] / begin;
		}
		double aside = sqrt(vw_dot(across, across));
		if (atan2(aside, ahead) <= step) {
			return;
		}
		for (int i = 0; i < 3; i++) {
			out[i] = cos(step) * from[i] / begin + sin(step) * across[i] / aside;
		}
	}
	double length = sqrt(vw_dot(out, out));
	for (int i = 0; i < 3; i++) {
		out[i] /= length;
	}
}

static const double vw_palm_place[3] = {-0.14, -0.10, -0.42}; // as the head sees it

// The left hand, raised with its palm towards the head (5.4).
static void
vw_palm(void)
{
	static const double towards[4] = {0, M_SQRT1_2, -M_SQRT1_2, 0}; // the fingers (-Z) go up, out of the palm (-Y) is the head
	XrHandJointLocationEXT *joints = sp.joints[0];
	struct sp_effector *ef = &sp.eff[SP_HAND_LEFT];
	double q[4], p[3], palm[4];
	quat_from_yaw_pitch(vw.yaw, vw.pitch, q);
	quat_rotate(q, vw_palm_place, p);
	quat_mul(q, towards, palm);
	for (int k = 0; k < XR_HAND_JOINT_COUNT_EXT; k++) {
		int f = k - XR_HAND_JOINT_INDEX_METACARPAL_EXT; // the thumb and the wrist do not matter
		const double local[3] = {f < 0 ? 0 : 0.022 * (1.5 - f / 5), f < 0 ? 0 : 0.03 * (f % 5), 0};
		double at[3];
		quat_rotate(q, local, at);
		for (int i = 0; i < 3; i++) {
			at[i] += vw.fl.eye.p[i] + p[i];
		}
		joints[k].locationFlags = XR_SPACE_LOCATION_POSITION_VALID_BIT | XR_SPACE_LOCATION_ORIENTATION_VALID_BIT |
		                          XR_SPACE_LOCATION_POSITION_TRACKED_BIT | XR_SPACE_LOCATION_ORIENTATION_TRACKED_BIT;
		joints[k].pose = (XrPosef){.orientation = {(float)palm[0], (float)palm[1], (float)palm[2], (float)palm[3]},
		                           .position = {(float)at[0], (float)at[1], (float)at[2]}};
	}
	ef->tracked = true;
	for (int i = 0; i < 3; i++) {
		ef->pose.p[i] = vw.fl.eye.p[i] + p[i];
	}
}

// The button only comes up for somebody who looks there, so the mouse goes there.
static void
vw_palm_look(void)
{
	double q[4], p[3], at[3] = {vw_palm_place[0] - 0.07, vw_palm_place[1] + 0.05, vw_palm_place[2] + 0.05}; // beside the thumb
	quat_from_yaw_pitch(vw.yaw, vw.pitch, q);
	quat_rotate(q, at, p);
	for (int i = 0; i < 3; i++) {
		p[i] += vw.fl.eye.p[i];
	}
	fl_point(&vw.fl, p, &vw.x, &vw.y);
}

static void
vw_input(void)
{
	const struct fl_eye *eye = &vw.fl.eye;
	double t = sh_seconds(), d[3];
	vw.told = false;
	vw_mouse_read(t);
	vw_mouse_step(t);
	vw_act_step(t);
	vw_look();
	fl_ray(&vw.fl, vw.x, vw.y, d);
	const double forth[3] = {0, 0, -1};
	double at[3]; // where the user points
	quat_rotate(eye->q, forth, at);
	if (!vw_by_head()) {
		memcpy(at, d, sizeof(at));
	}

	if (vw.wheel && t - vw.wheel_t > VW_WHEEL_REST && !vw_wheel_waits()) {
		vw.wheel = vw.pulls = vw.turns = false;
	} else if (vw.wheel && !vw.pulls && !vw.turns && !sh.core.press.active && (vw.wheel_x != 0 || vw.wheel_y != 0)) {
		const struct sc *c = &sh.core;
		int region, corner, lit = c->hover_node;
		double x, y;
		int n = sc_pick(c, eye->p, at, &region, &corner, &x, &y);
		bool pulls = vw_pulls(n, corner, x, y);
		if (pulls && lit >= 0 && (lit != n || !vw_pulls(lit, c->hover_corner, c->hover_x, c->hover_y)) && t < vw.moved_t + VW_REST) {
			vw.wheel_t = t; // what was under the mouse before is still lit, and a pinch would take that (4.3)
		} else {
			vw.pulls = pulls;
			vw.turns = !pulls;
		}
	}
	if (vw.turns) {
		vw_turn(vw.yaw + vw.wheel_x / VW_NOTCH_DP * VW_NOTCH_DEG, vw.pitch + vw.wheel_y / VW_NOTCH_DP * VW_NOTCH_DEG);
		vw.wheel_x = vw.wheel_y = 0;
	}
	if (!vw.down || !vw_by_two()) {
		vw.second = 0;
	} else if (vw.second || (vw.steps != 0 && t > vw.button_t + VW_CLICK)) {
		vw.second++;
		vw.steps = fmin(fmax(vw.steps, -VW_ZOOMS), VW_ZOOMS);
	}
	bool wheel = vw.wheel && vw.pulls && !vw.down;
	bool longer = vw.t < vw.long_until; // also in the first frame after that: the rules count what they have seen
	bool closed = vw.down || vw.long_down || longer || wheel;
	if (vw.down || !longer) { // the right button is a pinch that rests, wherever the mouse goes meanwhile
		memcpy(vw.aim, d, sizeof(d));
	}
	vw.left = closed && (vw.closed ? vw.left : !wheel && vw_at_palm(eye->p, d));
	vw.closed = closed;
	vw.t = t;
	sp.live = true;
	sp.gaze_valid = !vw.blind;
	memcpy(sp.gaze_origin, eye->p, sizeof(eye->p));
	sc_correct(vw.wrong, eye->q, d, sp.gaze_dir);
	for (int e = 0; e < SP_EFFECTORS; e++) {
		sp.eff[e].tracked = false;
	}
	sp.stick_y[0] = sp.stick_y[1] = 0;
	sp.joints[0][XR_HAND_JOINT_PALM_EXT].locationFlags = sp.joints[1][XR_HAND_JOINT_PALM_EXT].locationFlags = 0;
	if (vw.controller) {
		// It is held where the eyes are, so that its ray meets what is under the mouse.
		struct sp_effector *ef = &sp.eff[SP_CTRL_LEFT + 1];
		double ray[3];
		vw_ray(vw.aim, ray);
		double yaw = atan2(-ray[0], -ray[2]) * 180 / M_PI, pitch = asin(fmin(fmax(ray[1], -1), 1)) * 180 / M_PI;
		ef->tracked = true;
		memcpy(ef->pose.p, eye->p, sizeof(eye->p));
		quat_from_yaw_pitch(yaw, pitch, ef->pose.q);
		ef->grip = closed && !wheel ? 1 : 0;
		if (vw.wheel && vw.down && vw.still && t > vw.button_t + VW_CLICK) { // before that it may still become a click
			sp.stick_y[1] = vw.wheel_up ? 1 : -1; // what the trigger holds goes away or comes near
		}
		vw.holds = false;
		return;
	}
	struct sp_effector *ef = &sp.eff[SP_HAND_LEFT + 1];
	ef->tracked = true;
	ef->grip = closed && !vw.left ? VW_CLOSED : VW_OPEN;
	vw_hand(vw.aim, wheel, ef->pose.p);
	if (vw.second) { // it is open when it comes, and only when it has closed the distance counts
		double more = vw.steps - sh.nodes[sh.core.press.node].win.notches; // than it is larger now, and a little beyond that
		double apart = pow(SH_NOTCH, vw.second > 2 ? vw.steps + (more > 0 ? 0.1 : more < 0 ? -0.1 : 0) : 0);
		double q[4], by[3], side[3] = {-VW_APART * apart, 0, 0};
		quat_from_yaw_pitch(vw.yaw, 0, q);
		quat_rotate(q, side, by);
		for (int i = 0; i < 3; i++) {
			sp.eff[SP_HAND_LEFT].pose.p[i] = ef->pose.p[i] + by[i];
		}
		sp.eff[SP_HAND_LEFT].tracked = true;
		sp.eff[SP_HAND_LEFT].grip = vw.second > 1 ? VW_CLOSED : VW_OPEN;
	}
	if (vw.palm) { // its button belongs to the hand it is at, everything else to the other one (5.4)
		vw_palm();
		sp.eff[SP_HAND_LEFT].grip = vw.left ? VW_CLOSED : VW_OPEN;
	}
}

/*
 * The picture.
 */

static void
vw_paint(void)
{
	static struct fl_quad quads[MO_ITEMS + 1];
	int n = 0;
	for (uint32_t i = 0; i < sh_frame.count; i++) {
		const XrCompositionLayerQuad *l = &sh_frame.quads[i];
		struct sc_pose at = {{l->pose.position.x, l->pose.position.y, l->pose.position.z},
		                     {l->pose.orientation.x, l->pose.orientation.y, l->pose.orientation.z, l->pose.orientation.w}}, room = at;
		if (l->space == g.view_space) {
			struct sc_pose head;
			memcpy(head.p, vw.fl.eye.p, sizeof(head.p));
			memcpy(head.q, vw.fl.eye.q, sizeof(head.q));
			sc_pose_mul(&head, &at, &room);
		}
		struct fl_quad *q = &quads[n++];
		*q = (struct fl_quad){.img = vw_chain(l->subImage.swapchain), .tw = l->subImage.imageRect.extent.width,
		                      .th = l->subImage.imageRect.extent.height, .w = l->size.width, .h = l->size.height};
		memcpy(q->p, room.p, sizeof(q->p));
		memcpy(q->q, room.q, sizeof(q->q));
		if (l->next) { // the only thing that sh_layer() puts there
			const XrCompositionLayerColorScaleBiasKHR *k = l->next;
			q->fade = 1 - k->colorScale.a;
		}
	}
	const struct su_view around = sh_surroundings();
	fl_surround(&vw.fl, &around);
	struct fl_rect r = fl_frame(&vw.fl, quads, n);
	vw.fresh = fl_union(vw.fresh, r);
	for (int i = 0; i < VW_BUFFERS; i++) {
		vw.buffers[i].old = fl_union(vw.buffers[i].old, r);
	}
}

static void
vw_dot_at(struct vw_buffer *b, int x, int y, uint32_t colour)
{
	if (x >= 0 && y >= 0 && x < b->w && y < b->h) {
		b->px[(size_t)y * (size_t)b->w + (size_t)x] = colour;
	}
}

static void
vw_ring(struct vw_buffer *b)
{
	double r = vw.down || vw.long_down ? VW_RING - 3 : VW_RING;
	for (int y = -VW_RING - 2; y <= VW_RING + 2; y++) {
		for (int x = -VW_RING - 2; x <= VW_RING + 2; x++) {
			double e = fabs(hypot(x, y) - r);
			if (e < 1.8) {
				vw_dot_at(b, (int)vw.x + x, (int)vw.y + y, e < 0.9 ? 0xffffffff : 0xff14201f);
			}
		}
	}
}

static void
vw_line(struct vw_buffer *b, double x0, double y0, double x1, double y1, uint32_t colour)
{
	int n = (int)fmin(fmax(fabs(x1 - x0), fabs(y1 - y0)), 8192);
	for (int i = 0; i <= n; i++) {
		double k = n ? (double)i / n : 0;
		vw_dot_at(b, (int)(x0 + k * (x1 - x0)), (int)(y0 + k * (y1 - y0)), colour);
	}
}

// The corners of a part of a node on the screen, clockwise from the upper left one; false: not in front of the eye
static bool
vw_corners(int n, double x, double y, double w, double h, double at[4][2])
{
	const struct sc_node *node = &sh.core.nodes[n];
	struct sc_pose pose;
	double mpdp;
	sc_node_drawn(&sh.core, n, &pose, &mpdp);
	for (int i = 0; i < 4; i++) {
		double px = i == 1 || i == 2 ? x + w : x, py = i > 1 ? y + h : y;
		const double local[3] = {(px - node->w_dp / 2) * mpdp, (node->h_dp / 2 - py) * mpdp, 0};
		double p[3];
		sc_qrot(pose.q, local, p);
		for (int k = 0; k < 3; k++) {
			p[k] += pose.p[k];
		}
		if (!fl_point(&vw.fl, p, &at[i][0], &at[i][1])) {
			return false;
		}
	}
	return true;
}

static void
vw_outline(struct vw_buffer *b)
{
	static const uint32_t colours[SC_R_KINDS] = {0xff3d86f5, 0xff30c070, 0xffe0a030, 0xff9060e0, 0xff808080};
	for (int n = 0; n < SC_MAX_NODES; n++) {
		const struct sc_node *node = &sh.core.nodes[n];
		double at[4][2];
		if (!node->used || !node->visible) {
			continue;
		}
		for (int k = -1; k < node->nregions; k++) {
			const struct sc_region *r = k >= 0 ? &node->regions[k] : NULL;
			if (r ? vw_corners(n, r->x, r->y, r->w, r->h, at) : vw_corners(n, 0, 0, node->w_dp, node->h_dp, at)) {
				for (int i = 0; i < 4; i++) {
					vw_line(b, at[i][0], at[i][1], at[(i + 1) & 3][0], at[(i + 1) & 3][1], r ? colours[r->kind] : 0xffffffff);
				}
			}
		}
	}
}

static void
vw_done(void *data, struct wl_callback *cb, uint32_t time)
{
	(void)data, (void)time;
	wl_callback_destroy(cb);
	vw.wait = NULL;
}

static const struct wl_callback_listener vw_done_listener = {.done = vw_done};

static void
vw_show(void)
{
	const struct fl_rect all = {0, 0, vw.fl.w, vw.fl.h};
	struct fl_rect ring = {0};
	if (!vw.configured || vw.wait) {
		return;
	}
	vw_paint();
	if (!vw.controller) { // a controller has the cursor of the shell
		ring = (struct fl_rect){(int)vw.x - VW_RING - 2, (int)vw.y - VW_RING - 2, (int)vw.x + VW_RING + 3, (int)vw.y + VW_RING + 3};
		ring = (struct fl_rect){ring.x0 > 0 ? ring.x0 : 0, ring.y0 > 0 ? ring.y0 : 0, ring.x1 < all.x1 ? ring.x1 : all.x1, ring.y1 < all.y1 ? ring.y1 : all.y1};
	}
	static bool was_down;
	bool down = vw.down || vw.long_down;
	if (!vw.outline && vw.fresh.x0 >= vw.fresh.x1 && !memcmp(&ring, &vw.ring, sizeof(ring)) && down == was_down) {
		return;
	}
	struct vw_buffer *b = vw_buffer_get();
	if (!b) {
		return;
	}
	was_down = down;
	for (int y = b->old.y0; y < b->old.y1; y++) {
		size_t at = (size_t)y * (size_t)b->w + (size_t)b->old.x0;
		memcpy(b->px + at, vw.fl.px + at, (size_t)(b->old.x1 - b->old.x0) * 4);
	}
	if (vw.outline) {
		vw_outline(b);
	}
	if (ring.x0 < ring.x1) {
		vw_ring(b);
	}
	b->old = vw.outline ? all : ring; // that is not in the picture
	struct fl_rect change = vw.outline ? all : fl_union(vw.fresh, fl_union(ring, vw.ring));
	vw.fresh = (struct fl_rect){0};
	vw.ring = vw.outline ? all : ring;
	wl_surface_attach(vw.surface, b->wl, 0, 0);
	wl_surface_damage_buffer(vw.surface, change.x0, change.y0, change.x1 - change.x0, change.y1 - change.y0);
	vw.wait = wl_surface_frame(vw.surface);
	wl_callback_add_listener(vw.wait, &vw_done_listener, NULL);
	wl_surface_commit(vw.surface);
	b->busy = true;
}

// Instead of sh_xr_frame().
static void
vw_frame(void)
{
	const int64_t step = 1000000000 / VW_HZ;
	int64_t now = sh_mono();
	pump(vw.next_ns > now ? (int)((vw.next_ns - now + 999999) / 1000000) : 0);
	now = sh_mono();
	if (now < vw.next_ns || !vw.configured) {
		return; // woken up by something else, or there is no window yet
	}
	vw.next_ns = now > vw.next_ns + 4 * step ? now + step : vw.next_ns + step;
	vw_input();
	sh_step(true);
	wl_display_flush(g.display); // what the applications are told
	sh_pictures();
	sh_layers();
	g.frames++;
	sh_state_save();
	vw_show();
	frame_log_write(now, now, sh_frame.windows, sh_frame.shown, sh_frame.nwindows);
}

/*
 * Commands.
 */

// The middle of a region in pixels of the view; w, h: how large it looks
static bool
vw_where(const char *node, const char *region, double *x, double *y, double *w, double *h, struct reply *r)
{
	int n = sc_node_find(&sh.core, node);
	if (n < 0 || !sh.core.nodes[n].visible) {
		rprintf(r, "ERR %s is not there\n", node);
		return false;
	}
	static const char *const corners[4] = {"@0", "@1", "@2", "@3"};
	const struct sc_node *s = &sh.core.nodes[n];
	struct sc_region part = {.w = s->w_dp, .h = s->h_dp};
	int k = region ? -1 : 0;
	for (int i = 0; region && i < 4; i++) {
		if (!strcmp(region, corners[i])) {
			part = (struct sc_region){.x = i & 1 ? s->w_dp + 18 : -22, .y = i & 2 ? s->h_dp + 18 : -22, .w = 4, .h = 4};
			k = i;
		}
	}
	for (int i = 0; region && i < s->nregions; i++) {
		if (!strcmp(s->regions[i].name, region)) {
			part = s->regions[i];
			k = i;
		}
	}
	if (k < 0) {
		rprintf(r, "ERR %s has no region %s\n", node, region);
		return false;
	}
	double at[4][2];
	if (!vw_corners(n, part.x, part.y, part.w, part.h, at)) {
		rprintf(r, "ERR %s is behind the head\n", node);
		return false;
	}
	*x = (at[0][0] + at[1][0] + at[2][0] + at[3][0]) / 4;
	*y = (at[0][1] + at[1][1] + at[2][1] + at[3][1]) / 4;
	*w = hypot(at[1][0] - at[0][0], at[1][1] - at[0][1]);
	*h = hypot(at[3][0] - at[0][0], at[3][1] - at[0][1]);
	if (*x < 0 || *y < 0 || *x >= vw.fl.w || *y >= vw.fl.h) {
		rprintf(r, "ERR %s is outside of the view\n", node);
		return false;
	}
	return true;
}

static bool
vw_switch(const char *word, bool *what)
{
	if (strcmp(word, "on") && strcmp(word, "off") && strcmp(word, "toggle")) {
		return false;
	}
	*what = word[0] == 't' ? !*what : word[1] == 'n';
	return true;
}

static void
vw_dump(const char *path, struct reply *r)
{
	vw_paint();
	FILE *f = fopen(path, "wb");
	if (!f) {
		rprintf(r, "ERR cannot write the file\n");
		return;
	}
	const size_t count = (size_t)vw.fl.w * (size_t)vw.fl.h;
	struct vw_buffer b = {.px = malloc(count * 4), .w = vw.fl.w, .h = vw.fl.h};
	bool ok = b.px != NULL;
	if (ok) {
		memcpy(b.px, vw.fl.px, count * 4);
		if (vw.outline) {
			vw_outline(&b);
		}
		fprintf(f, "P6\n%d %d\n255\n", b.w, b.h);
	}
	for (size_t i = 0; ok && i < count; i++) {
		const uint8_t c[3] = {(uint8_t)(b.px[i] >> 16), (uint8_t)(b.px[i] >> 8), (uint8_t)b.px[i]};
		fwrite(c, 1, 3, f);
	}
	ok = !ferror(f) && ok;
	ok = fclose(f) == 0 && ok;
	free(b.px);
	rprintf(r, ok ? "OK %dx%d\n" : "ERR cannot write %dx%d pixels\n", vw.fl.w, vw.fl.h);
}

// false: not a command of the view
static bool
vw_command(const char *line, struct reply *r)
{
	char copy[4096], *argv[8], *rest = NULL;
	int argc = 0;
	snprintf(copy, sizeof(copy), "%s", line);
	for (char *tok = strtok_r(copy, " \t\r\n", &rest); tok && argc < 8; tok = strtok_r(NULL, " \t\r\n", &rest)) {
		argv[argc++] = tok;
	}
	if (argc == 3 && !strcmp(argv[0], "dump") && !strcmp(argv[1], "view")) {
		vw_dump(argv[2], r);
		return true;
	}
	if (argc == 0 || strcmp(argv[0], "view")) {
		return false;
	}
	const char *what = argc > 1 ? argv[1] : "";
	double x, y, w, h, dx, dy;
	bool ok = false;
	if (argc == 1) {
		rprintf(r, "OK\nview size=%dx%d x=%.1f y=%.1f mouse=%s head=%.1f,%.1f zoom=%.2f palm=%d outline=%d waiting=%d\n", vw.fl.w,
		        vw.fl.h, vw.x, vw.y, vw.controller ? "controller" : "hand", vw.yaw, vw.pitch, vw.zoom, vw.palm, vw.outline, vw.nacts);
		return true;
	} else if (!strcmp(what, "point") && argc == 4 && parse_double(argv[2], &x) && parse_double(argv[3], &y)) {
		ok = vw_act_add(0, true, fmin(fmax(x, 0), vw.fl.w - 1), fmin(fmax(y, 0), vw.fl.h - 1), -1);
	} else if (!strcmp(what, "button") && argc == 3 && (!strcmp(argv[2], "down") || !strcmp(argv[2], "up"))) {
		ok = vw_act_add(0, false, 0, 0, argv[2][0] == 'd');
	} else if (!strcmp(what, "look") && argc == 4 && parse_double(argv[2], &x) && parse_double(argv[3], &y)) {
		vw_turn(x, y);
		vw_look(); // "view where" may follow at once
		ok = true;
	} else if (!strcmp(what, "zoom") && argc == 3 && parse_double(argv[2], &x) && x >= 1 && x <= 8) {
		if (vw.zoom == 1) { // "toggle" goes back there
			vw.back[0] = vw.yaw;
			vw.back[1] = vw.pitch;
		}
		vw.zoom = x;
		vw_look();
		ok = true;
	} else if (!strcmp(what, "zoom") && argc == 3 && !strcmp(argv[2], "toggle")) {
		bool in = vw.zoom == 1;
		double d[3];
		fl_ray(&vw.fl, vw.x, vw.y, d);
		vw.zoom = in ? 3 : 1;
		if (in) {
			vw.back[0] = vw.yaw;
			vw.back[1] = vw.pitch;
			vw_turn(atan2(-d[0], -d[2]) * 180 / M_PI, asin(fmin(fmax(d[1], -1), 1)) * 180 / M_PI);
		} else {
			vw_turn(vw.back[0], vw.back[1]);
		}
		vw_look();
		ok = true;
	} else if (!strcmp(what, "tap") && argc >= 3 && argc <= 5) {
		bool longer = argc > 3 && !strcmp(argv[argc - 1], "long");
		if (!vw_where(argv[2], argc - longer > 3 ? argv[3] : NULL, &x, &y, &w, &h, r)) {
			return true;
		}
		ok = vw.nacts + 4 <= VW_ACTS && vw_act_pinch(&x, &y) && vw_act_add(longer ? VW_LONG : 0.1, false, 0, 0, 0);
	} else if (!strcmp(what, "drag") && argc == 6 && parse_double(argv[4], &dx) && parse_double(argv[5], &dy)) {
		if (!vw_where(argv[2], argv[3], &x, &y, &w, &h, r)) {
			return true;
		}
		ok = vw.nacts + 6 <= VW_ACTS && vw_act_pinch(&x, &y);
		dx = fmin(fmax(x + dx, 0), vw.fl.w - 1); // a mouse does not leave the picture either
		dy = fmin(fmax(y + dy, 0), vw.fl.h - 1);
		ok = ok && vw_act_add(0.05, false, 0, 0, -1) && vw_act_add(0.6, true, dx, dy, -1) && vw_act_add(0.2, false, 0, 0, 0);
	} else if (!strcmp(what, "where") && (argc == 3 || argc == 4)) {
		if (vw_where(argv[2], argc == 4 ? argv[3] : NULL, &x, &y, &w, &h, r)) {
			rprintf(r, "OK %.1f %.1f %.1f %.1f\n", x, y, w, h);
		}
		return true;
	} else if (!strcmp(what, "type") && argc == 3) {
		ok = !strcmp(argv[2], "hand") || !strcmp(argv[2], "controller") || !strcmp(argv[2], "toggle");
		vw.controller = ok ? argv[2][0] == 't' ? !vw.controller : argv[2][0] == 'c' : vw.controller;
		if (!vw.controller && !sh.core.press.active) {
			sh.core.ctrl_on = false; // the rules wait half a second for a controller that is gone (4.1); this one has been put away
		}
	} else if (!strcmp(what, "palm") && argc == 3) {
		ok = vw_switch(argv[2], &vw.palm);
		if (ok && vw.palm) {
			if (vw.zoom > 1) { // the hand is beside what is seen larger
				vw.zoom = 1;
				vw_turn(vw.back[0], vw.back[1]);
				vw_look();
			}
			vw_palm_look();
		}
	} else if (!strcmp(what, "eyes")) {
		double wrong[6] = {0};
		ok = argc == 2 || (argc == 3 && !strcmp(argv[2], "off")) || argc == 8;
		for (int i = 0; argc == 8 && i < 6; i++) {
			ok = ok && parse_double(argv[2 + i], &wrong[i]);
		}
		if (ok) {
			vw.blind = argc == 3;
			sh.exact = argc != 8; // only eyes that are wrong are corrected
			memcpy(vw.wrong, wrong, sizeof(wrong));
		}
	} else if (!strcmp(what, "outline") && argc == 3) {
		ok = vw_switch(argv[2], &vw.outline);
		vw.fresh = (struct fl_rect){0, 0, vw.fl.w, vw.fl.h};
	} else if (!strcmp(what, "idle") && argc == 2) {
		rprintf(r, vw.told || vw.nacts || vw.down ? "BUSY\n" : "OK\n");
		return true;
	}
	vw.told = vw.told || ok;
	rprintf(r, ok ? "OK\n" : "ERR wrong arguments, or too much at once\n");
	return true;
}

static void
vw_stop(void)
{
	fl_free(&vw.fl);
	if (vw.mouse_fd >= 0) {
		close(vw.mouse_fd);
	}
}
