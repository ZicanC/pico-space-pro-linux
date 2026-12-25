// SPDX-License-Identifier: BSL-1.0
/*
 * shell_core - the rules of the spatial shell: where windows and panels are, what the user points
 * at, what a pinch does. The rules and all numbers are written down in desktop/docs/05-shell.md;
 * the section numbers in the comments below refer to it. When the two disagree, the document is right.
 *
 * This code knows nothing of OpenXR, Vulkan or Wayland. It is fed once per frame with the poses of
 * head, eyes, hands and controllers and answers with events and with the list of what to draw. All
 * times come from the caller, so a replayed recording gives the same events every time, and the
 * unit tests run on any machine with a C compiler.
 *
 * Coordinates: right handed, metres, +X right, +Y up, -Z forward; quaternions are x y z w. All
 * poses are in the room frame. The pose of a node is the pose of its centre: +X right, +Y up, the
 * node faces +Z (as an OpenXR quad layer). Sizes and positions inside a node are in dp, measured
 * from its top left corner, x to the right, y down.
 */
#ifndef PSL_SHELL_CORE_H
#define PSL_SHELL_CORE_H

#include <stdbool.h>

#define SC_MAX_NODES 64
#define SC_MAX_REGIONS 72
#define SC_MAX_EVENTS 256
#define SC_NAME 32
#define SC_DP_M 0.0008 // metres per dp at scale 1
#define SC_SEEN 0.02   // of less immersion nothing is drawn (6.6)
#define SC_MAX_SPACE 99 // the largest number of a space (3.12); they count from 1
#define SC_GROUP 3     // windows in a group, at most (3.13)
#define SC_DOTS 5      // points that are measured for the eyes (4.6)

struct sc_pose
{
	double p[3], q[4];
};

/*
 * Nodes: everything that is drawn as one rectangle.
 */

enum sc_kind
{
	SC_WINDOW, // an application window
	// attached to another node (3.6)
	SC_BAR,    // the bar under a window
	SC_MENU,   // a list of choices that belongs to a bar or to an item of a panel
	SC_TIP,    // the name of a button that has been looked at for a while; is never hit
	SC_CORNER, // the drop beside the corner of a window that is being looked at (3.3); one for all windows; never hit
	SC_CURSOR, // the dot where a controller or the head points (4.1); one; never hit
	// only one of these at a time (3.4)
	SC_LIBRARY,
	SC_CONTROL,
	SC_TASKS,
	SC_NOTES,
	SC_SPACES,
	// 3.5
	SC_DOCK,
	// in front of the head (3.7)
	SC_DIALOG, // modal
	SC_POWER,  // modal
	SC_PIN,    // modal; the keys of the lock screen (6.9)
	SC_SETUP,  // only while the headset is set up (6.8)
	SC_TOAST,  // never hit
	SC_VOLUME,
	SC_IMMERSION, // never hit
	SC_POPUP,
	SC_LESSON,
	// at the hand (5.4); is never hit by a ray
	SC_PALM,
	// 3.8
	SC_KEYBOARD,
	SC_KINDS
};

// The names of the kinds in the protocol and in logs: "window", "bar", "menu", "tip", "corner", "cursor",
// "library", "control", "tasks", "notes", "spaces", "dock", "dialog", "power", "pin", "setup", "toast", "volume",
// "immersion", "popup", "lesson", "palm", "keyboard".
const char *sc_kind_name(enum sc_kind kind);
int sc_kind_from_name(const char *name); // -1: no such kind
bool sc_kind_exclusive(enum sc_kind kind); // library ... spaces
bool sc_kind_attached(enum sc_kind kind);  // bar, menu, tip
bool sc_kind_headed(enum sc_kind kind);    // dialog ... lesson
bool sc_kind_modal(enum sc_kind kind);     // dialog, power, pin

enum sc_region_kind
{
	SC_R_BUTTON, // highlighted when pointed at, clicked
	SC_R_MOVE,   // the same, and pinch + move moves the node (a bar: the window it belongs to)
	SC_R_SLIDER, // the same, and pinch + move gives SC_EV_DRAG
	SC_R_SCROLL, // not highlighted; pinch + move inside it, also when it began on a button in it, gives SC_EV_DRAG
	SC_R_AREA,   // not highlighted, not clicked: only stops the ray (the plate behind the buttons). That of a bar is pointed at (4.3)
	SC_R_KINDS
};
const char *sc_region_kind_name(enum sc_region_kind kind); // "button", "move", "slider", "scroll", "area"
int sc_region_kind_from_name(const char *name);            // -1: no such kind

struct sc_region
{
	char name[SC_NAME];
	enum sc_region_kind kind;
	double x, y, w, h; // dp
};

enum sc_align
{
	SC_BELOW, // the middle of the upper edge of the node is at the anchor point
	SC_ABOVE, // the middle of the lower edge of the node is at the anchor point
};

struct sc_node
{
	bool used;
	char id[SC_NAME];
	enum sc_kind kind;
	double w_dp, h_dp;
	struct sc_region regions[SC_MAX_REGIONS]; // later ones are on top of earlier ones
	int nregions;

	// attached nodes: the node they belong to, the anchor point in it (dp of that node; not used for bars), how far
	// they stand out from it (their own dp)
	int parent; // -1: none
	double ax, ay, lift;
	enum sc_align align;

	bool wanted;  // asked for with sc_show(), not hidden since (windows: placed at least once)
	bool placed;  // pose and mpdp are set
	bool visible; // drawn and hit at this moment
	bool min;     // windows: minimised
	bool locked;  // windows: stays where it is when the view is recentered (3.2)
	bool one_size; // windows: the user cannot change it, so there is nothing to pull at the corners (3.3)
	bool upper;   // dock: has its place above the horizon (3.5)
	bool always;  // toast: everybody may read it, so it is there also while the headset is locked (6.9)
	bool at_once; // it has gone without fading, and nothing is left of it in the picture (3.11)

	struct sc_pose pose; // where it stands, without the step back of 3.4
	double mpdp;         // metres per dp: width in metres = w_dp * mpdp
	double back;         // windows, dock: how far it steps back while a panel is open (m)
	double back0;        // windows, dock: how far back it stood when that began (3.4)
	double k;            // windows, the dock, panels: the divisor of 2.2 that its size was made with
	double order_d;      // windows: the distance from the head that the drawing order goes by (3.10)
	double user_d;       // keyboard: how far from the head it is as long as it is open (3.8)
	int row;             // windows: which place it has in the row of windows of 3.1, -1: none
	unsigned long used_n; // windows: grows every time the window gets the focus

	int space;    // windows: the space it belongs to (3.12)
	int host;     // windows: the main window of its group, this one itself if it is that; -1: it is alone (3.13)
	int seat;     // in the group: -1 left of the main window or above it, 0 the main window, 1 right of it or below (sc_seat())
	bool stacked; // the group stands one above the other
	double centre[3]; // windows: what it faces and its group is arranged around (2.3): where the head was when the user did that
	                  // last, or what a hand from afar turned it around (3.2)

	int from;         // the node it is to be placed from once the head is known, or -1
	bool called;      // windows: it was called to the front, or has come up, while nobody could tell whether it is in view (3.1, 3.12)
	double since;     // time of the last change of visible
	double calm_t;    // headed nodes: since when the head has been calm and the node out of the middle, or -1
	double settle;    // it has been let go here: the time constant its picture takes for the rest of the way (3.2), 0: none (s)
	unsigned jumps;   // windows: grows when it was called from where it could not be seen: its picture does not slide then (3.1)
};

/*
 * Input of one frame.
 */

struct sc_hand_in
{
	bool tracked;      // the tips of thumb and index finger are known
	double pinch_m;    // distance between them
	double pinch_p[3]; // the point between them
	bool tip_valid;    // the tip of the index finger is known
	double tip[3];
	bool palm_valid;   // the four below are known
	double palm_p[3];  // middle of the palm
	double palm_n[3];  // unit vector out of the palm
	double palm_f[3];  // unit vector along the stretched fingers
	double open;       // 0 fist ... 1 all fingers stretched
};

struct sc_ctrl_in
{
	bool tracked;
	struct sc_pose aim; // the ray leaves along -Z
	double trigger;     // 0 ... 1
	double stick_y;     // -1 ... 1, up is positive
};

struct sc_input
{
	double t; // seconds; never goes back
	bool head_valid;
	struct sc_pose head;
	bool gaze_valid;
	double gaze_o[3], gaze_d[3];
	struct sc_hand_in hand[2]; // left, right
	struct sc_ctrl_in ctrl[2]; // left, right
};

enum sc_key
{
	SC_KEY_CROWN,       // the crown is pressed
	SC_KEY_FUNCTION,    // the key at the other side
	SC_KEY_VOLUME_UP,
	SC_KEY_VOLUME_DOWN,
	SC_KEYS
};
int sc_key_from_name(const char *name); // "crown", "function", "volume_up", "volume_down"; -1: no such key

/*
 * Events. node is an index into sc.nodes and stays valid until the node is removed; region is an index into its
 * regions, or -1 for the content of a window. x, y are dp in the node.
 */

enum sc_phase
{
	SC_BEGIN,
	SC_MOVE,
	SC_END,
	SC_CANCEL, // the hand was lost or the node went away
};
const char *sc_phase_name(enum sc_phase phase); // "begin", "move", "end", "cancel"

enum sc_source
{
	SC_BY_NONE,
	SC_BY_EYES,       // looking; clicking with a pinch of either hand
	SC_BY_HEAD,       // the middle of the view; clicking with a pinch
	SC_BY_CTRL_LEFT,  // the ray of a controller and its trigger
	SC_BY_CTRL_RIGHT,
	SC_BY_TOUCH_LEFT, // the tip of a finger, or a pinch right at the thing (5.5)
	SC_BY_TOUCH_RIGHT,
	SC_BY_PALM,
	SC_BY_KEY,
	SC_BY_PROGRAM, // a command or the shell asked for it
};
// "none", "eyes", "head", "ctrl_left", "ctrl_right", "touch_left", "touch_right", "palm", "key", "program"
const char *sc_source_name(enum sc_source source);

enum sc_event_type
{
	SC_EV_HOVER, // node, region, corner: what is pointed at from now on (4.3). node -1: nothing. Window content: region -1
	SC_EV_POINT, // window content: a controller points at x, y (4.5)
	// a press (4.4): DOWN CLICK | DOWN LONG UP | DOWN DRAG... UP | DOWN LONG DRAG... UP | DOWN WINDOW_MOVE... UP
	SC_EV_DOWN,  // node, region, x, y
	SC_EV_LONG,  // it has been held still for the long press time; x, y as in DOWN
	SC_EV_DRAG,  // phase; x, y: where the held point is now; dx, dy: since it began to move, after LONG since DOWN; held: after LONG
	SC_EV_UP,    // the press ended without a click. flag: right after LONG, without a drag; x, y as in DOWN
	SC_EV_CLICK, // the press ended as a click; x, y as in DOWN
	SC_EV_WINDOW_MOVE,   // phase; the pose of the node changed (windows, dock, keyboard); by; at the end value: how far off the keyboard is
	SC_EV_WINDOW_RESIZE, // phase, corner, w_dp, h_dp: the node has this size now, the user pulls at a corner
	SC_EV_ZOOM,          // phase, value: two hands pull the content of a window apart or together; x, y as in DOWN
	SC_EV_LOCKED,        // node, flag
	SC_EV_SHOWN,         // node, flag: visible or not; reason
	SC_EV_FOCUS,         // node: the window the keyboard should go to; -1: none
	SC_EV_IMMERSION,     // value, phase: SC_MOVE for every change, SC_END one second after the last one
	SC_EV_ACTION,        // action, by
	SC_EV_SAFETY,        // flag: the user has walked out of the safety circle, or is back (6.7)
	SC_EV_JOIN,          // flag: node, which the user holds, joins the group of the window other when it is let go now (3.13)
	SC_EV_DOT,           // dot: how it went with the point the user was asked to look at (4.6)
	SC_EV_EYES,          // flag: the eyes are lost, the head points for them meanwhile; false: they are back (4.6)
};
// "hover", "point", "down", "long", "drag", "up", "click", "move", "resize", "zoom", "locked", "shown", "focus", "immersion", "action", "safety",
// "join", "dot", "eyes"
const char *sc_event_name(enum sc_event_type type);

enum sc_reason
{
	SC_WHY_ASKED,    // sc_show(), sc_hide(), sc_window_place(), sc_window_min() ...
	SC_WHY_HOME,     // the home rule (6.1)
	SC_WHY_REPLACED, // another panel of the same group took its place; the keyboard: a panel came up (3.4)
	SC_WHY_WINDOW,   // a window came up or was clicked
	SC_WHY_OUTSIDE,  // a pinch outside of a menu, or on nothing beside a panel
	SC_WHY_AWAY,     // the user walked away from it
	SC_WHY_PARENT,   // the node it is attached to went away or came back
	SC_WHY_ONLY,     // focus view of one window (3.9)
	SC_WHY_ROOM,     // the room is being looked at (6.3)
	SC_WHY_EMPTY,    // the last window went away, so the library came up (3.4)
	SC_WHY_HAND,     // palm button, cursor, corner: the user points there or no longer does
	SC_WHY_SPACE,    // the user has gone to another space, or the window has (3.12)
	SC_WHY_GROUP,    // the bar of a window that has joined a group, or left it (3.13)
	SC_WHY_MODE,     // locked, being set up, or open again (6.8)
};
// "asked", "home", "replaced", "window", "outside", "away", "parent", "only", "room", "empty", "hand", "space", "group", "mode"
const char *sc_reason_name(enum sc_reason reason);

enum sc_action
{
	SC_ACT_HOME,        // the home rule was applied
	SC_ACT_CONTROL,     // the control centre is asked for (palm button held, function key once)
	SC_ACT_RECENTER,    // everything was put in front of the user again
	SC_ACT_ROOM_ON,     // the room is being looked at: nothing but messages and the palm button is drawn
	SC_ACT_ROOM_OFF,
	SC_ACT_POINTING,    // function key four times: change between eyes and head
	SC_ACT_SCREENSHOT,  // volume up while the function key is held
	SC_ACT_VOLUME_UP,
	SC_ACT_VOLUME_DOWN,
	SC_ACT_NEXT, // these three only while the headset is set up (6.8): the crown is turned, turned back, pressed
	SC_ACT_PREVIOUS,
	SC_ACT_CHOOSE,
};
// "home", "control", "recenter", "room_on", "room_off", "pointing", "screenshot", "volume_up", "volume_down", "next", "previous", "choose"
const char *sc_action_name(enum sc_action action);

// How a point went that the user was asked to look at (4.6).
enum sc_dot
{
	SC_DOT_OK,
	SC_DOT_LOST,   // the eyes were not seen
	SC_DOT_MOVING, // they did not rest
	SC_DOT_HEAD,   // the head was turning
	SC_DOT_FAR,    // they were on something else
};
const char *sc_dot_name(enum sc_dot dot); // "ok", "lost", "moving", "head", "far"

// What there is and what the keys do (6.8).
enum sc_mode
{
	SC_MODE_OPEN,  // everything
	SC_MODE_SHUT,  // locked: only the keys of the lock screen
	SC_MODE_SETUP, // being set up: only the pages for that
	SC_MODES
};
const char *sc_mode_name(enum sc_mode mode); // "open", "shut", "setup"
int sc_mode_from_name(const char *name);     // -1: no such mode

struct sc_event
{
	enum sc_event_type type;
	double t;
	int node, region;
	int corner; // HOVER, WINDOW_RESIZE: the corner of the window as in sc_press; otherwise -1
	double x, y, dx, dy;
	double w_dp, h_dp;
	double value;
	bool flag, held;
	enum sc_phase phase;
	enum sc_source by;
	enum sc_reason reason;
	enum sc_action action;
	int other; // JOIN
	enum sc_dot dot;
};

/*
 * Settings (7). sc_init() sets the defaults; the caller may change them at any time between two steps.
 */

enum sc_pointing
{
	SC_POINT_EYES, // the eyes; the head when the eyes are not tracked
	SC_POINT_HEAD, // always the head
};

struct sc_config
{
	enum sc_pointing pointing;
	double gaze_s;       // time constant for small movements of the eyes (4.1); 0: they are followed at once, too
	double eyes[6];      // how the eyes of this user are corrected (4.6); all 0: not at all
	double pinch_close_m, pinch_open_m;
	double window_k;     // divisor of the size rule for windows; the dock and the library go by it as well (2.2)
	double min_w, min_h; // smallest and largest window (dp)
	double max_w, max_h;
	double keyboard_d;   // how far from the head the keyboard opens, 0.30 to 1.0; where the user has put it last (3.8)
	bool palm;           // the palm button is used
	bool touch;          // fingers can touch things (5.5)
	bool typing;         // there is a real keyboard: hands that lie on it do not pinch (5.7)
	bool mr;             // the room is seen behind everything, so immersion hides it (6.5)
};

/*
 * The state. It is public so that the caller and the tests can read it, but it is changed only through the
 * functions below (cfg excepted).
 */

struct sc_press
{
	bool active;
	enum sc_source by;
	int hand;     // 0, 1: the hand or controller that holds it
	bool finger;  // by touch: the tip of the index finger is on it; false: two fingers have taken hold of it
	int node, region;
	int corner;   // 0 top left, 1 top right, 2 bottom left, 3 bottom right of the window node; -1: none
	int scroll;   // the scroll region the press is in, or -1
	bool is_long, is_drag, is_move, is_resize;
	bool is_zoom; // the other hand has closed as well (5.6)
	bool dead;    // moved, but there is nothing to drag here
	bool quiet;   // nobody hears of it and nothing moves with it: it has closed a panel (3.4), or lies on the plate of a bar (4.3)
	bool spent;   // quiet because of a panel: nothing comes of it, however the hand goes on
	double t0;        // when it began
	double held;      // for how long it has been closed for certain
	double x0, y0;    // where it began (dp in the node)
	double x, y;      // where the held point is now
	double x1, y1;    // is_drag, is_resize: the way of the held point counts from here (4.4)
	double point0[3]; // where it began, room frame
	double hand0[3];  // hands: the pinch point relative to the neck when it began, or began to move; by touch: the point in the room
	double neck0[3];
	double gain;      // hands: how much further than the hand the held point goes; not for what goes round with them (3.2)
	double ray_len;   // controllers: distance to the held point along the ray
	int target;       // is_move: the node that moves
	struct sc_pose pose0; // of that node, with its middle for p (is_resize: of the window)
	double mpdp0, law0;   // how large it was then (metres per dp), and how large 2.2 has a new one there
	double by0[3];    // is_move: how far the held point had gone when that began
	double off[3], own[4], left; // is_move: a window faced another point then and was turned otherwise; so much of that is left (3.2)
	// is_move, by a hand from afar (3.2): both go round the same point
	double spot[3];       // the held point, from the middle of the target or the lower edge of a window (dp)
	double aim[3], dir[3]; // the directions of that point and of the middle of the target, in the frame of the hand
	double at[3];         // where the hand has been seen last (its pinch point, room frame)
	double reach, far;    // how far the hand and the held point are from the point they go round
	double to[3];         // where the middle belongs; it follows within a few frames
	double speed[3];      // how fast it does that (m/s)
	double w0, h0;    // is_resize
	double apart0, zoom; // is_zoom: how far apart the hands were when it began; the factor that was sent last
	double sent_t;    // when it began to move; is_resize: when the last SC_MOVE was sent
	double start[3];  // is_move: where the node stood
	bool apart[SC_MAX_NODES]; // is_move: the bars it has been away from since then (3.13)
};

struct sc_seen
{
	double t;
	int node;
	double x, y;
};

// A hand that may be close to something (5.5).
struct sc_near
{
	bool near;   // so close that it touches and takes hold of things
	int node;    // what the finger is in front of and will touch next, or -1
	double depth; // how far in front of it (m)
	bool down;   // the finger has touched something and has not been taken back yet
	double low;  // since then: the smallest distance in front of the surface
	double p0[3], n0[3]; // since then: where that was, and the direction out of the surface
	int on, back; // for how many frames the finger has been coming straight on, going straight back fast
	double tip[3], t; // where it was in the last frame, and when that was; t < 0: not known
	double up_t;      // when the finger was down last
	double pinch_t;   // when the hand was closed last
};

// Where the windows of a space were arranged from (3.12, 6.4).
struct sc_stand
{
	bool known;
	struct sc_pose origin; // the position of the head, and its yaw only
	double front;          // of other surroundings there (6.6), while the user is not there
	bool left;             // the user has been there and has gone, with the head at left_p, looking towards left_yaw
	double left_p[3], left_yaw;
	bool row_valid;        // the row of windows of 3.1
	double row_dir[3], row_pos[3];
};

// What the eyes did in one frame while the user was asked to look at a point (4.6), in the frame of the head, degrees.
struct sc_glance
{
	double t;
	bool seen;           // false: they were not
	double yaw, pitch;   // not corrected
	double to_yaw, to_pitch; // where the point was
	double head_w;       // how fast the head was turning
};

struct sc_keystate
{
	bool down, spent; // spent: this press has already done something else than a click
	double t_down, t_up;
	int count; // clicks that wait for more; the keys for the volume: how often it has been repeated
	bool done; // the crown: the library has come up already, though it may be the first of two clicks (6.2)
	double t_next; // the keys for the volume: when it repeats next
	bool early; // a release came without its press, at t_early
	double t_early;
};

struct sc
{
	struct sc_config cfg;
	struct sc_node nodes[SC_MAX_NODES];

	struct sc_event events[SC_MAX_EVENTS]; // ring
	int ev_head, ev_count;
	unsigned long ev_lost;

	double t;
	bool have_head; // it has been tracked at least once
	bool head_ok;   // it is tracked in this frame
	struct sc_pose head;
	double head_v, head_w; // m/s and degrees per second, smoothed

	enum sc_mode mode;
	int space; // the one the user is in
	struct sc_stand stand[SC_MAX_SPACE + 1];
	unsigned long brought; // grows whenever the windows are brought to where the user is now, all at once

	// pointing (4.1)
	enum sc_source pointer; // what points now; SC_BY_NONE: nothing
	double ray_o[3], ray_d[3];
	bool gaze_ok;           // gaze_d is set
	double gaze_o[3], gaze_d[3]; // filtered
	double gaze_t;               // when the eyes were seen last
	bool hand_open[2];   // it has been open since it was seen last: the next closing counts
	bool hand_closed[2];
	double hand_t[2];    // when it was tracked last
	bool ctrl_on;        // a controller points, not eyes or head
	int ctrl;            // which one
	bool ctrl_was[2];    // tracked in the last frame
	double ctrl_seen[2]; // when it was tracked last
	bool trig_down[2];
	double ctrl_t;       // when a controller was used last
	struct sc_near near[2]; // 5.5

	// what is highlighted (4.3)
	int hover_node, hover_region, hover_corner;
	int cand_node, cand_region, cand_corner; // what has been pointed at instead since cand_t
	double cand_t;                           // -1: no candidate
	double hover_x, hover_y;                 // where the ray meets the hovered node (dp)
	double reach;                            // distance to the last hit, for the cursor
	struct sc_seen seen[64];                 // points looked at in window contents, a ring (4.2)
	int seen_head, seen_n;

	// 4.6
	bool gaze_had;             // the eyes have been seen at least once
	double blind_t;            // since when the head is seen, but not the eyes
	bool gaze_gone;            // SC_EV_EYES has said that they are lost
	bool measuring;            // the user is asked to look at points
	int dot_node;              // the panel with the points, or -1
	bool dot_waits;            // one of them, at dot_x, dot_y, has not been measured yet
	double dot_x, dot_y;
	struct sc_glance glance[64]; // since then, a ring
	int glance_head, glance_n;
	int dot;                        // which of the points of 4.6 that is
	struct sc_glance dots[SC_DOTS]; // what has been measured
	bool dot_ok[SC_DOTS];           // for these

	struct sc_press press;

	int focus; // window with the keyboard focus, or -1
	int only;  // window in focus view, or -1; a group goes with it
	unsigned long used_n;

	// 3.13: the window that is being moved could join the one with the bar next to its own
	int join_with;  // or -1
	double join_t;  // since when
	bool join_on;   // for long enough: SC_EV_JOIN has said so

	double shift, shift_t; // 0 ... 1: how much of the way from sc_node.back0 to sc_node.back has been gone (3.4)
	bool shift_on;

	// palm button (5.4)
	int palm_hand; // 0, 1, or -1
	double palm_p[2][3], palm_t[2]; // where the hand has been resting, and since when
	double palm_bad_t;              // since when the conditions to stay fail, or -1
	bool palm_down, palm_spent;
	double palm_t0, palm_p0[3];

	struct sc_keystate keys[SC_KEYS];
	double turned; // the part of a step the crown has been turned while the headset is set up (6.8)
	double immersion, immersion_t; // as it was set; immersion_t: time of the last change, or -1 when SC_END was sent
	bool room;

	// other surroundings (6.6) and the safety circle (6.7)
	bool scenery;     // a picture of them is chosen
	double front;     // its front: yaw, degrees
	double circle[3]; // its middle: where the head was when it began to count, or when the view was recentered last
	bool counts;      // the user would not see where they go
	double safety;    // 0 ... 1: this much of the immersion is drawn
	bool far;         // SC_EV_SAFETY has said that the user has walked out of the circle
};

/*
 * Functions. Those that change something put their events into the ring; sc_step() is not needed for that.
 */

void sc_init(struct sc *c);

// Nodes. sc_node_add() returns the index, or -1 (table full, bad name, or the id exists).
int sc_node_add(struct sc *c, const char *id, enum sc_kind kind);
void sc_node_remove(struct sc *c, int n);
int sc_node_find(const struct sc *c, const char *id); // -1: none
int sc_node_kind(const struct sc *c, enum sc_kind kind); // the first node of this kind, -1: none
void sc_node_size(struct sc *c, int n, double w_dp, double h_dp);
bool sc_node_regions(struct sc *c, int n, const struct sc_region *r, int count); // false: too many
void sc_node_attach(struct sc *c, int n, int parent, double ax, double ay, enum sc_align align, double lift);

// Show and hide a node that is not a window. from: the node the user acted on (-1: none), which decides where a
// panel comes up (3.4). A node that is already visible is placed again when it is out of view.
void sc_show(struct sc *c, int n, int from);
void sc_hide(struct sc *c, int n);
void sc_hide_now(struct sc *c, int n); // it does not fade either (3.11)
void sc_toast_always(struct sc *c, int n, bool always); // see sc_node; false to begin with

// Windows. A new window is not visible until sc_window_place() puts it where new windows go (3.1) or
// sc_window_set() gives it a pose and a width from outside.
void sc_window_place(struct sc *c, int n, int from);
void sc_window_set(struct sc *c, int n, const struct sc_pose *pose, double width_m);
// What the last run knew of a space (6.4): the place its windows were arranged for, where the front of other surroundings is
// (6.6), and where the head was when the user left it and its yaw (x, y, z, yaw), or NULL. yaw, front: degrees
void sc_set_stand(struct sc *c, int space, const double p[3], double yaw, double front, const double left[4]);
void sc_window_min(struct sc *c, int n, bool min); // false: the same as sc_window_raise(c, n, -1)
void sc_window_lock(struct sc *c, int n, bool locked);
void sc_window_one_size(struct sc *c, int n); // nobody can pull at its corners from now on (3.3)
// Visible again, focused, and where it can be seen (3.1). from: as for sc_window_place(), when it has to be placed again.
void sc_window_raise(struct sc *c, int n, int from);
void sc_window_only(struct sc *c, int n); // focus view; -1 ends it

// Spaces (3.12). A window belongs to the one the user is in when it is added.
void sc_space(struct sc *c, int space); // the user goes there
// The one the user is in has this number, with all that is in it. When it is not open and there is no window yet, it is as if nobody
// had been there (6.4).
void sc_space_name(struct sc *c, int space);
void sc_window_space(struct sc *c, int n, int space); // the window goes there, and its group with it; the user stays
void sc_window_fetch(struct sc *c, int n, int from); // they come to where the user is. from: as for sc_window_raise()

// Groups (3.13).
bool sc_can_join(const struct sc *c, int n, int with);
void sc_window_join(struct sc *c, int n, int with); // nothing happens when it cannot
void sc_window_split(struct sc *c, int n);          // the group of n is none any more
void sc_window_stack(struct sc *c, int n, bool stacked);
// The group as it was in the last run: n was at this seat of the group of host. Both have been given their places; that of host
// counts. centre: see sc_node, or NULL
void sc_window_seat(struct sc *c, int n, int host, int seat, bool stacked, const double centre[3]);
bool sc_together(const struct sc *c, int a, int b); // the same window, or two of one group
int sc_members(const struct sc *c, int n, int out[SC_GROUP]); // from left to right, or downwards; a window alone: that one
int sc_seat(const struct sc *c, int n); // where it stands: -1 left of the main window or above it, 0 it is that one, 1 right or below

// Eyes (4.6). sc_dot(): the user is asked to look at this point of a node from now on, the one with the number which (0 ... 4);
// the next pinch, pull at a trigger or press of the crown says that they do, and SC_EV_DOT how it went. sc_dots_fit(): the
// correction that goes with all of them; worst: how far one of them is from where the others say that it is (degrees),
// which: the number of that one. false: they do not go together; which is -1 when it is not because of a single one.
void sc_dots_begin(struct sc *c);
void sc_dot(struct sc *c, int which, int n, double x, double y);
bool sc_dots_fit(struct sc *c, double out[6], double *worst, int *which);
void sc_dots_end(struct sc *c);

// Keys and actions.
void sc_key(struct sc *c, enum sc_key key, bool down, double t);
void sc_crown_turn(struct sc *c, double turns, double t); // 1.0: one full turn towards more immersion
void sc_home(struct sc *c, enum sc_source by);
void sc_recenter(struct sc *c, enum sc_source by);
void sc_dock(struct sc *c); // 3.5: the dock comes to where it was at first, if it is there at all
void sc_room(struct sc *c, bool on, enum sc_source by);
void sc_set_mode(struct sc *c, enum sc_mode mode); // 6.8
void sc_set_immersion(struct sc *c, double value);
double sc_immersion_drawn(const struct sc *c); // less than what was set when the user has walked away (6.7)
void sc_set_scenery(struct sc *c, bool on);    // a picture of other surroundings is chosen, or none (6.6)
void sc_set_window_k(struct sc *c, double k); // cfg.window_k; everything has its new size at once, not with the next frame

// One frame.
void sc_step(struct sc *c, const struct sc_input *in);
bool sc_event_next(struct sc *c, struct sc_event *e);

// What to draw in this frame, first to last (3.10). Returns the number of entries.
struct sc_draw
{
	int node;
	struct sc_pose pose;
	double w_m, h_m;
};
int sc_draw_list(const struct sc *c, struct sc_draw *out, int max);

/*
 * Geometry, also used by the caller and by the tests.
 */

double sc_law(double distance, double k);       // metres per dp of 2.2
double sc_kind_k(const struct sc *c, enum sc_kind kind);
double sc_ease(double x);                       // the curve of all movements (3.4), 0 ... 1
double sc_ease_back(double v);                  // the x with sc_ease(x) = v
void sc_neck(const struct sc_pose *head, double out[3]); // 4.4
// Where a hand that moves something from afar has to be for the held point to come to at (3.2). When that is too near or too far, at becomes
// where it comes to instead, seen from the head in the same direction.
void sc_hand_to(const struct sc *c, double at[3], double hand[3]);
// The orientation of a node at p for a head at head_p, upright (2.3; high above them the rules turn its top to the top of their head).
// panel: the rule for panels instead of windows.
void sc_facing(const double head_p[3], const double p[3], bool panel, double out_q[4]);
// The point at a distance from the head in a direction given by yaw (left is positive) and elevation in degrees.
void sc_direction(const double head_p[3], double yaw_deg, double elev_deg, double distance, double out[3]);
// 4.6: where the eyes really look when they seem to look into direction d; both in the room. by: the six numbers
void sc_correct(const double by[6], const double head_q[4], const double d[3], double out[3]);
double sc_yaw_deg(const double q[4]);   // which way a head faces (2.1)
double sc_pitch_deg(const double q[4]); // how high it looks
bool sc_in_view(const struct sc_pose *head, const struct sc_pose *window); // 3.1: not out of view, not from behind
// Pose and metres per dp a node is drawn with in this frame.
void sc_node_drawn(const struct sc *c, int n, struct sc_pose *pose, double *mpdp);
// Where a ray meets the plane of a rectangle from its front: distance along the ray, or -1; x, y in dp.
double sc_ray(const double o[3], const double d[3], const struct sc_pose *pose, double mpdp, double w_dp, double h_dp,
              double *x, double *y);
// The topmost node under a ray (3.10) and the region hit, or -1. corner: 0 ... 3 in the resize zone of a window (3.3),
// otherwise -1.
int sc_pick(const struct sc *c, const double o[3], const double d[3], int *region, int *corner, double *x, double *y);

void sc_qmul(const double a[4], const double b[4], double out[4]);
void sc_qrot(const double q[4], const double v[3], double out[3]);
void sc_qnorm(double q[4]);
void sc_pose_mul(const struct sc_pose *a, const struct sc_pose *b, struct sc_pose *out); // b given in the frame a
void sc_pose_inv(const struct sc_pose *a, struct sc_pose *out);

#endif
