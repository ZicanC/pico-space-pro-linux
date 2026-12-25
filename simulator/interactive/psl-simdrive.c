/* psl-simdrive: mouse and keyboard -> simulated headset, for the interactive simulator (M5.5).
 *
 * Runs in the guest (root). Reads the guest's keyboard and mouse (the virtio input devices QEMU
 * feeds from the host window) and sends the head pose, the gaze and the right controller or the
 * right hand to copro-sim's live socket (struct sim_live, monado/pico-swan/sim/sim.c,
 * COPRO_SIM_LIVE).
 *
 * Two modes, switched with F1 (or the middle mouse button):
 *   view  the keyboard and mouse are grabbed (EVIOCGRAB), the desktop does not see them.
 *         W A S D: move, E / Q: up / down, Shift: faster. R: back to the start pose.
 *         What the mouse does depends on what points, switched with F2:
 *         controller (at the start)
 *             Mouse: turn the head. The ray of the right controller is the view ray, so pointing
 *             at a window and holding the left button (trigger) grabs it. Right button: squeeze.
 *         eyes and hand
 *             Mouse: move the gaze inside the view; beyond its edge the head turns along.
 *             Left button: pinch of the right hand; while it is held the hand follows the gaze.
 *             Right button held: the head turns, the eyes stay on their spot of the room.
 *             No controller is tracked.
 *             With --serial there is neither gaze nor hand (the Vivian model takes only the head
 *             and the controllers out of a record): the ray of the right controller stands in for
 *             the gaze, the left button is its trigger.
 *         H: the crown, J: the function key, - and =: volume, [ and ]: turn the crown, V: the headset
 *         is taken off, and put on again; X: lock, left and right: the space before, and after (--control).
 *   app   nothing is grabbed: the desktop (sway) gets the keyboard and mouse as usual, the head
 *         stays where it was.
 * The head starts in view mode at the start pose. Releasing the mouse to macOS is QEMU's
 * business (Ctrl+Option+G in the Cocoa window), not this program's.
 *
 * usage: psl-simdrive --live <socket> | --serial <port> [--status <file>] [--start x,y,z,yaw_deg]
 *                     [--mode view|app] [--rate <Hz>] [--record <file>] [--control <socket>]
 * --live: copro-sim's datagram socket (fast mode). --serial: a virtio-serial port
 * (/dev/virtio-ports/psl.live) whose host end the launcher connects to the Vivian model's
 * sim-live chardev (full mode); the same 160-byte records, written back to back.
 * --record: every key, button and motion event read from any device, in either mode, one line each
 * "<CLOCK_MONOTONIC ns> <k|m> <type> <code> <value>" (k keyboard, m mouse; no EV_SYN). The host
 * launcher replays such a file through QMP to repeat a session (launch.py replay).
 * --control: psl-spaced's control socket (desktop/docs/05-shell.md 8.5). The keys that stand for
 * the headset's own go there, one command per connection as psl-spacectl sends them. No test kernel
 * has uinput, so they cannot be key events. The same for shortcuts of the desktop, which gets no key
 * in view mode.
 * Status (rewritten about 10 times a second): one line "mode=… seq=… head=x,y,z yaw=… pitch=…
 * trigger=… squeeze=… keyboards=… mice=… events=… switches=… last_input_ns=…" (CLOCK_MONOTONIC of the last
 * mouse motion applied to the head or the eyes) "… points=controller|hand eyes=yaw,pitch pinch=…"
 * (degrees from the middle of the view; 0 open, 1 closed), for tests and for the host launcher.
 * Not a vendor mechanism; the simulator invents the whole path. */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <math.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

/* Wire format: keep in step with struct sim_live in monado/pico-swan/sim/sim.c. */
#define SIM_LIVE_MAGIC   0x564c5350u
#define SIM_LIVE_VERSION 1u
#define SIM_LIVE_HEAD    0x1u
#define SIM_LIVE_RCTL    0x2u
#define SIM_LIVE_GAZE    0x4u
#define SIM_LIVE_RHAND   0x8u           /* rctl_*, trigger: grab point, direction and pinch of the right hand */
struct sim_live {
    uint32_t magic, version, seq, flags;
    double head_p[3], head_q[4];
    double rctl_p[3], rctl_q[4];
    float trigger, squeeze, stick_x, stick_y;
    uint32_t buttons;
    float gaze[3];
};
_Static_assert(sizeof(struct sim_live) == 160, "struct sim_live is a wire format");

#define MAX_DEV 16
#define BITS_LONG (8 * sizeof(long))
#define TEST_BIT(b, a) (((a)[(b) / BITS_LONG] >> ((b) % BITS_LONG)) & 1)

static const double DEG = 3.14159265358979323846 / 180.0;
static const double TURN_PER_COUNT = 0.12 * 3.14159265358979323846 / 180.0;  /* mouse counts -> rad */
static const double WALK = 1.2, RUN = 3.0;                                    /* m/s */
static const double PITCH_MAX = 85.0 * 3.14159265358979323846 / 180.0;
/* Eyes and hand: how far the eyes turn from the middle of the view before the head turns along. */
static const double EYES_YAW_MAX = 20.0 * 3.14159265358979323846 / 180.0;
static const double EYES_PITCH_MAX = 15.0 * 3.14159265358979323846 / 180.0;
/* The open right hand, from the head, in the direction of the body. At 0.45 m from the head, what
 * it scrolls or resizes in the desktop turns by about the angle of the gaze. A window that it moves
 * goes round a point behind the head (desktop/docs/05-shell.md, 3.2): it follows the gaze roughly
 * and comes nearer or goes farther away meanwhile. */
static const double HAND_REST[3] = { 0.15, -0.32, -0.28 };
/* The desktop measures a hand from this point of the head. While the hand holds something it keeps its
 * place relative to it when the head alone turns: then what it scrolls or resizes stays where it is. */
static const double NECK[3] = { 0.0, -0.08, 0.08 };
static const double PINCH_S = 0.05;     /* s from open to closed and back */
static const double CLOSED_S = 0.06;    /* a click is made at least this long: a few frames of the desktop */
static const double GLIDE_S = 0.1;      /* time constant of the open hand on its way back to the resting place */
static const double CROWN_STEP = 0.05;  /* turns per press of [ or ] */
static const double CROWN_WAIT_S = 0.3, CROWN_NEXT_S = 0.1;     /* held: the first and the further repeats */
static const double REPLY_S = 10.0;     /* how long the desktop may take to answer: it does so between two frames */

/* Keys of the headset, as psl-spacectl calls them. */
static const struct { int code; const char *what; } HEADSET_KEYS[] = {
    { KEY_H, "key crown" }, { KEY_J, "key function" }, { KEY_MINUS, "key volume_down" }, { KEY_EQUAL, "key volume_up" },
};
#define HEADSET_KEY_COUNT (sizeof HEADSET_KEYS / sizeof HEADSET_KEYS[0])
/* Shortcuts of the desktop. */
static const struct { int code; const char *what, *how; } SHORTCUTS[] = {
    { KEY_X, "shell", "lock" }, { KEY_LEFT, "shell space", "previous" }, { KEY_RIGHT, "shell space", "next" },
};
#define SHORTCUT_COUNT (sizeof SHORTCUTS / sizeof SHORTCUTS[0])

struct dev { int fd; char path[300]; char name[96]; int keyboard, mouse, grabbed; };
static struct dev g_dev[MAX_DEV];
static int g_ndev;
static volatile sig_atomic_t g_stop;

static int g_view = 1;                  /* 1 view mode, 0 app mode */
static double g_pos[3], g_yaw, g_pitch, g_start[4];
static int g_keys[KEY_MAX + 1];         /* held keys and mouse buttons */
static int g_hand;                      /* F2: 1 eyes and hand, 0 controller */
static int g_model;                     /* --serial: the receiver knows neither hands nor a gaze */
static double g_eyes[2];                /* yaw, pitch from the middle of the view, rad */
static double g_pinch, g_closed_s;      /* 0 open ... 1 closed; for how long it has been closed */
static int g_closing, g_click;          /* the hand closes or is closed; a press waits for the next pinch */
static double g_press_s;                /* how much longer the trigger stays pressed when the button is released */
static int g_press_new;                 /* it went down since the last step, that is after the time the step is for */
static double g_arm[3], g_hand_yaw;     /* grab point of the hand from the neck, in the room; direction of the hand */
static double g_arm0[3], g_look0[3], g_reach;   /* when the pinch began: g_arm, the gaze, distance from the head */
static uint64_t g_events, g_switches;
static long long g_last_input_ns;       /* CLOCK_MONOTONIC of the last event that turned head or eyes (latency tests) */
static FILE *g_rec;                     /* --record */
static uint64_t g_recorded;

struct command { const char *what, *how; double turns; };       /* what NULL: the crown turns */
static const char *g_control;           /* --control */
static struct command g_queue[32];      /* waiting to be sent, one at a time so that they stay in order */
static int g_queued;
static int g_ctl = -1;                  /* connection that waits for its reply */
static double g_ctl_t;                  /* since when */
static int g_ctl_bad;                   /* the last command failed (and that has been said) */
static double g_crown_s;                /* how long [ or ] has been held, less the repeats made */
static int g_off;                       /* V: the headset has been taken off */

static void on_stop(int s) { (void)s; g_stop = 1; }

static double now_s(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec * 1e-9;
}

static long long now_ns(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

static double limit(double v, double max) { return v > max ? max : v < -max ? -max : v; }

/* o = v turned up by pitch (about +X), then left by yaw (about +Y): from the head to the room. */
static void turn(const double v[3], double yaw, double pitch, double o[3])
{
    const double cy = cos(yaw), sy = sin(yaw), cp = cos(pitch), sp = sin(pitch);
    const double x = v[0], y = cp * v[1] - sp * v[2], z = sp * v[1] + cp * v[2];
    o[0] = cy * x + sy * z;
    o[1] = y;
    o[2] = cy * z - sy * x;
}

/* Yaw and pitch that turn "straight ahead" (-Z) to the unit vector d. */
static void angles_of(const double d[3], double *yaw, double *pitch)
{
    *yaw = atan2(-d[0], -d[2]);
    *pitch = asin(limit(d[1], 1.0));
}

/* Where the eyes look, a unit vector in the head's frame and in the room. */
static void gaze(double head[3], double room[3])
{
    static const double AHEAD[3] = { 0.0, 0.0, -1.0 };
    turn(AHEAD, g_eyes[0], g_eyes[1], head);
    turn(head, g_yaw, g_pitch, room);
}

static void turn_head(double yaw, double pitch)
{
    g_yaw += yaw;
    g_pitch = limit(g_pitch + pitch, PITCH_MAX);
}

/* Point the eyes along d (room), as far as they turn. */
static void eyes_to(const double d[3])
{
    double h[3], yaw, pitch;
    turn(d, -g_yaw, 0.0, h);            /* undo the yaw, then the pitch */
    turn(h, 0.0, -g_pitch, h);
    angles_of(h, &yaw, &pitch);
    g_eyes[0] = limit(yaw, EYES_YAW_MAX);
    g_eyes[1] = limit(pitch, EYES_PITCH_MAX);
}

/* One mouse motion, as an angle. */
static void mouse_turn(double yaw, double pitch)
{
    if (!g_hand) {
        turn_head(yaw, pitch);
    } else if (g_keys[BTN_RIGHT]) {
        double head[3], room[3];
        gaze(head, room);
        turn_head(yaw, pitch);
        eyes_to(room);
    } else {
        yaw += g_eyes[0];
        pitch += g_eyes[1];
        g_eyes[0] = limit(yaw, EYES_YAW_MAX);
        g_eyes[1] = limit(pitch, EYES_PITCH_MAX);
        turn_head(yaw - g_eyes[0], pitch - g_eyes[1]);
    }
}

/* Move the open hand the part k of the way to its resting place. */
static void rest_hand(double k)
{
    double neck[3], rest[3];
    turn(NECK, g_yaw, g_pitch, neck);
    turn(HAND_REST, g_yaw, 0.0, rest);
    for (int i = 0; i < 3; i++)
        g_arm[i] += k * (rest[i] - neck[i] - g_arm[i]);
    g_hand_yaw = g_yaw;
}

/* The pinch and the hand. Closed, the hand moves by its distance from the head times the change of
 * the gaze, so that what it pulls stays about where one looks. */
static void step_hand(double dt)
{
    double head[3], look[3];
    gaze(head, look);
    if (!g_closing && g_pinch <= 0.0) {
        rest_hand(1.0 - exp(-dt / GLIDE_S));
        if (!g_keys[BTN_LEFT] && !g_click)
            return;
        double neck[3], d2 = 0.0;
        turn(NECK, g_yaw, g_pitch, neck);
        for (int i = 0; i < 3; i++) {
            g_arm0[i] = g_arm[i];
            g_look0[i] = look[i];
            d2 += (neck[i] + g_arm[i]) * (neck[i] + g_arm[i]);
        }
        g_reach = sqrt(d2);
        g_closing = 1;
        g_click = 0;
        g_closed_s = 0.0;
    }
    if (g_closing) {
        if (g_pinch >= 1.0)
            g_closed_s += dt;
        g_pinch = fmin(1.0, g_pinch + dt / PINCH_S);
        g_closing = (g_keys[BTN_LEFT] && !g_click) || g_closed_s < CLOSED_S;
    } else {
        g_pinch = fmax(0.0, g_pinch - dt / PINCH_S);
    }
    for (int i = 0; i < 3; i++)
        g_arm[i] = g_arm0[i] + g_reach * (look[i] - g_look0[i]);
}

/* Say it once when the desktop stops taking the keys, and once when it takes them again. */
static void control_result(const char *error)
{
    if ((error != NULL) != g_ctl_bad)
        fprintf(stderr, "psl-simdrive: %s: %s\n", g_control, error ? error : "answers again");
    g_ctl_bad = error != NULL;
}

static void queue_command(const char *what, const char *how, double turns)
{
    struct command *last = g_queued ? &g_queue[g_queued - 1] : NULL;
    if (!g_control)
        return;
    if (!what && last && !last->what)
        last->turns += turns;           /* has not been sent yet: one longer turn */
    else if (g_queued < (int)(sizeof g_queue / sizeof g_queue[0]))
        g_queue[g_queued++] = (struct command){ what, how, turns };
}

/* Take the reply of the command that is under way, then send the next one. Never waits. */
static void step_control(double t)
{
    if (g_ctl >= 0) {
        char re[128];
        ssize_t n = recv(g_ctl, re, sizeof re - 1, MSG_DONTWAIT);
        if (n < 0 && (errno == EAGAIN || errno == EINTR) && t - g_ctl_t < REPLY_S)
            return;
        re[n > 0 ? n : 0] = 0;
        re[strcspn(re, "\n")] = 0;
        control_result(!strncmp(re, "OK", 2) ? NULL : re[0] ? re : "no reply");
        close(g_ctl);
        g_ctl = -1;
    }
    if (!g_queued)
        return;
    const struct command c = g_queue[0];
    memmove(g_queue, g_queue + 1, (size_t)--g_queued * sizeof c);
    char line[64];
    const int len = c.what ? snprintf(line, sizeof line, "%s %s\n", c.what, c.how)
                           : snprintf(line, sizeof line, "crown %.2f\n", c.turns);
    struct sockaddr_un sa = { .sun_family = AF_UNIX };
    snprintf(sa.sun_path, sizeof sa.sun_path, "%s", g_control);
    g_ctl = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    g_ctl_t = t;
    if (g_ctl >= 0 && connect(g_ctl, (struct sockaddr *)&sa, sizeof sa) == 0 &&
        send(g_ctl, line, (size_t)len, MSG_NOSIGNAL) == len)
        return;
    control_result(strerror(errno));
    if (g_ctl >= 0)
        close(g_ctl);
    g_ctl = -1;
    g_queued = 0;                       /* nobody there: what waits is lost as well */
}

/* A key that stands for one of the headset, or for a shortcut, went down or up. */
static void headset_key(int code, int down)
{
    for (size_t i = 0; i < HEADSET_KEY_COUNT; i++)
        if (HEADSET_KEYS[i].code == code)
            queue_command(HEADSET_KEYS[i].what, down ? "down" : "up", 0.0);
    for (size_t i = 0; i < SHORTCUT_COUNT; i++)
        if (down && SHORTCUTS[i].code == code)
            queue_command(SHORTCUTS[i].what, SHORTCUTS[i].how, 0.0);
    if (down && code == KEY_V) {
        g_off = !g_off;
        queue_command("worn", g_off ? "off" : "on", 0.0);
    }
    if (down && (code == KEY_LEFTBRACE || code == KEY_RIGHTBRACE)) {
        queue_command(NULL, NULL, code == KEY_RIGHTBRACE ? CROWN_STEP : -CROWN_STEP);
        g_crown_s = 0.0;
    }
}

/* [ or ] held: the crown goes on turning, whether the keyboard repeats keys or not. */
static void step_crown(double dt)
{
    const int dir = g_keys[KEY_RIGHTBRACE] - g_keys[KEY_LEFTBRACE];
    if (!dir)
        return;
    g_crown_s += dt;
    for (; g_crown_s >= CROWN_WAIT_S; g_crown_s -= CROWN_NEXT_S)
        queue_command(NULL, NULL, dir * CROWN_STEP);
}

static void grab_all(int on)
{
    for (int i = 0; i < g_ndev; i++) {
        if (g_dev[i].grabbed == on)
            continue;
        if (ioctl(g_dev[i].fd, EVIOCGRAB, (void *)(intptr_t)on) == 0)
            g_dev[i].grabbed = on;
        else
            fprintf(stderr, "psl-simdrive: %s %s: %s\n", on ? "grab" : "ungrab", g_dev[i].path, strerror(errno));
    }
}

static void set_mode(int view)
{
    if (view == g_view)
        return;
    g_view = view;
    g_switches++;
    for (size_t i = 0; i < HEADSET_KEY_COUNT; i++)
        if (g_keys[HEADSET_KEYS[i].code])
            headset_key(HEADSET_KEYS[i].code, 0);
    memset(g_keys, 0, sizeof g_keys);   /* keys held across the switch must not keep moving the head */
    g_press_s = 0.0;
    grab_all(view);
    printf("psl-simdrive: mode %s\n", view ? "view" : "app");
    fflush(stdout);
}

/* F2: the controller points, or the eyes do and the hand pinches. */
static void set_hand(int on)
{
    g_hand = on;
    g_keys[BTN_LEFT] = g_keys[BTN_RIGHT] = 0;   /* held for the other way */
    g_eyes[0] = g_eyes[1] = 0.0;
    g_pinch = g_press_s = 0.0;
    g_closing = g_click = 0;
    rest_hand(1.0);
    printf("psl-simdrive: pointing with %s\n", on ? "eyes and hand" : "the controller");
    fflush(stdout);
}

static void reset_pose(void)
{
    g_pos[0] = g_start[0]; g_pos[1] = g_start[1]; g_pos[2] = g_start[2];
    g_yaw = g_start[3] * DEG;
    g_pitch = 0.0;
    g_eyes[0] = g_eyes[1] = 0.0;
}

/* Open every event device that is a keyboard or a relative pointer. */
static void scan_devices(void)
{
    DIR *d = opendir("/dev/input");
    if (!d)
        return;
    struct dirent *e;
    while ((e = readdir(d)) && g_ndev < MAX_DEV) {
        if (strncmp(e->d_name, "event", 5))
            continue;
        char path[300];
        snprintf(path, sizeof path, "/dev/input/%s", e->d_name);
        int known = 0;
        for (int i = 0; i < g_ndev; i++)
            known |= !strcmp(g_dev[i].path, path);
        if (known)
            continue;
        int fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (fd < 0)
            continue;
        unsigned long evb[(EV_MAX + BITS_LONG) / BITS_LONG] = { 0 }, keyb[(KEY_MAX + BITS_LONG) / BITS_LONG] = { 0 },
                      relb[(REL_MAX + BITS_LONG) / BITS_LONG] = { 0 };
        ioctl(fd, EVIOCGBIT(0, sizeof evb), evb);
        ioctl(fd, EVIOCGBIT(EV_KEY, sizeof keyb), keyb);
        ioctl(fd, EVIOCGBIT(EV_REL, sizeof relb), relb);
        struct dev v = { .fd = fd };
        v.keyboard = TEST_BIT(EV_KEY, evb) && TEST_BIT(KEY_A, keyb) && TEST_BIT(KEY_F1, keyb);
        v.mouse = TEST_BIT(EV_REL, evb) && TEST_BIT(REL_X, relb) && TEST_BIT(REL_Y, relb);
        if (!v.keyboard && !v.mouse) {
            close(fd);
            continue;
        }
        snprintf(v.path, sizeof v.path, "%s", path);
        if (ioctl(fd, EVIOCGNAME(sizeof v.name), v.name) < 0)
            strcpy(v.name, "?");
        g_dev[g_ndev++] = v;
        if (g_view && ioctl(fd, EVIOCGRAB, (void *)1) == 0)
            g_dev[g_ndev - 1].grabbed = 1;
        printf("psl-simdrive: input %s \"%s\"%s%s\n", path, v.name, v.keyboard ? " keyboard" : "",
               v.mouse ? " mouse" : "");
        fflush(stdout);
    }
    closedir(d);
}

static void record(const struct dev *d, const struct input_event *ev)
{
    if (!g_rec || ev->type == EV_SYN || ev->type == EV_MSC)
        return;
    fprintf(g_rec, "%lld %c %u %u %d\n", now_ns(), d->keyboard ? 'k' : 'm', ev->type, ev->code, ev->value);
    g_recorded++;
}

static void handle(const struct input_event *ev)
{
    g_events++;
    if (ev->type == EV_KEY) {
        const int down = ev->value != 0;        /* 1 press, 2 autorepeat, 0 release */
        if ((ev->code == KEY_F1 || ev->code == BTN_MIDDLE) && ev->value == 1) {
            set_mode(!g_view);
            return;
        }
        if (!g_view || ev->code > KEY_MAX || g_keys[ev->code] == down)
            return;                             /* also autorepeat, and the release of a key pressed in app mode */
        g_keys[ev->code] = down;
        if (ev->code == KEY_F2 && down)
            set_hand(!g_hand);
        else if (ev->code == KEY_R && down)
            reset_pose();
        else if (ev->code == BTN_LEFT && down) {
            g_click = g_press_new = 1;
            g_press_s = CLOSED_S;
        } else {
            headset_key(ev->code, down);
        }
    } else if (ev->type == EV_REL && g_view) {
        g_last_input_ns = now_ns();
        if (ev->code == REL_X)
            mouse_turn(ev->value * -TURN_PER_COUNT, 0.0);       /* mouse right -> turn right */
        else if (ev->code == REL_Y)
            mouse_turn(0.0, ev->value * -TURN_PER_COUNT);       /* mouse down -> look down */
    }
}

static void walk(double dt)
{
    const double v = (g_keys[KEY_LEFTSHIFT] || g_keys[KEY_RIGHTSHIFT]) ? RUN : WALK;
    const double fwd = (g_keys[KEY_W] ? 1.0 : 0.0) - (g_keys[KEY_S] ? 1.0 : 0.0);
    const double side = (g_keys[KEY_D] ? 1.0 : 0.0) - (g_keys[KEY_A] ? 1.0 : 0.0);
    const double up = (g_keys[KEY_E] ? 1.0 : 0.0) - (g_keys[KEY_Q] ? 1.0 : 0.0);
    /* OpenXR: -Z forward; yaw is about +Y, so forward = (-sin yaw, 0, -cos yaw), right = (cos yaw, 0, -sin yaw). */
    g_pos[0] += v * dt * (fwd * -sin(g_yaw) + side * cos(g_yaw));
    g_pos[2] += v * dt * (fwd * -cos(g_yaw) + side * -sin(g_yaw));
    g_pos[1] += v * dt * up;
    if (g_pos[1] < 0.2)
        g_pos[1] = 0.2;
    if (g_pos[1] > 2.5)
        g_pos[1] = 2.5;
}

static void step(double dt)
{
    if (g_view) {
        walk(dt);
        step_crown(dt);
        if (!g_press_new)
            g_press_s = fmax(0.0, g_press_s - dt);
        g_press_new = 0;
    }
    if (g_hand && !g_model)
        step_hand(dt);                  /* in app mode as well: there the pinch opens */
}

/* q = q_yaw (about +Y) * q_pitch (about +X); x y z w. */
static void yaw_pitch_quat(double yaw, double pitch, double q[4])
{
    const double cy = cos(yaw / 2), sy = sin(yaw / 2), cp = cos(pitch / 2), sp = sin(pitch / 2);
    q[0] = cy * sp;
    q[1] = sy * cp;
    q[2] = -sy * sp;
    q[3] = cy * cp;
}

/* The buttons of the right controller. */
static float trigger(void) { return (g_keys[BTN_LEFT] || g_press_s > 0.0) && (!g_hand || g_model) ? 1.0f : 0.0f; }
static float squeeze(void) { return g_keys[BTN_RIGHT] && !g_hand ? 1.0f : 0.0f; }

static void fill(struct sim_live *m, uint32_t seq)
{
    memset(m, 0, sizeof *m);
    m->magic = SIM_LIVE_MAGIC;
    m->version = SIM_LIVE_VERSION;
    m->seq = seq;
    double head[3], room[3], yaw = g_yaw, pitch = g_pitch;
    gaze(head, room);
    m->gaze[0] = (float)head[0];
    m->gaze[1] = (float)head[1];
    m->gaze[2] = (float)-head[2];               /* +z forward on the wire */
    for (int i = 0; i < 3; i++)
        m->head_p[i] = m->rctl_p[i] = g_pos[i];
    yaw_pitch_quat(g_yaw, g_pitch, m->head_q);
    if (g_hand && !g_model) {
        double neck[3];
        m->flags = SIM_LIVE_HEAD | SIM_LIVE_RHAND | SIM_LIVE_GAZE;
        turn(NECK, g_yaw, g_pitch, neck);
        for (int i = 0; i < 3; i++)
            m->rctl_p[i] += neck[i] + g_arm[i];
        yaw_pitch_quat(g_hand_yaw, 0.0, m->rctl_q);
        m->trigger = (float)g_pinch;
        return;
    }
    m->flags = SIM_LIVE_HEAD | SIM_LIVE_RCTL | SIM_LIVE_GAZE;
    if (g_hand)
        angles_of(room, &yaw, &pitch);
    yaw_pitch_quat(yaw, pitch, m->rctl_q);      /* the controller ray is the view ray, or the gaze */
    m->trigger = trigger();
    m->squeeze = squeeze();
    /* The driver derives the trigger click from the analog value (>= 0.7); bit 7 is trigger touch
     * (enum pswan_ctrl_button in the pico_swan driver). */
    m->buttons = trigger() > 0.0f ? 1u << 7 : 0u;
}

static void write_status(const char *path, uint32_t seq)
{
    if (!path)
        return;
    char tmp[256];
    snprintf(tmp, sizeof tmp, "%s.tmp", path);
    FILE *f = fopen(tmp, "w");
    if (!f)
        return;
    int nk = 0, nm = 0;
    for (int i = 0; i < g_ndev; i++) {
        nk += g_dev[i].keyboard;
        nm += g_dev[i].mouse;
    }
    fprintf(f, "mode=%s seq=%u head=%.4f,%.4f,%.4f yaw=%.3f pitch=%.3f trigger=%.1f squeeze=%.1f keyboards=%d mice=%d "
               "events=%llu switches=%llu last_input_ns=%lld recorded=%llu now_ns=%lld points=%s eyes=%.2f,%.2f "
               "pinch=%.2f\n",
            g_view ? "view" : "app", seq, g_pos[0], g_pos[1], g_pos[2], g_yaw / DEG, g_pitch / DEG, trigger(),
            squeeze(), nk, nm, (unsigned long long)g_events, (unsigned long long)g_switches, g_last_input_ns,
            (unsigned long long)g_recorded, now_ns(), g_hand ? "hand" : "controller", g_eyes[0] / DEG,
            g_eyes[1] / DEG, g_pinch);
    fclose(f);
    rename(tmp, path);
}

int main(int argc, char **argv)
{
    const char *live = NULL, *status = NULL, *rec = NULL, *serial = NULL;
    double rate = 250.0;
    g_start[0] = 0.0; g_start[1] = 1.62; g_start[2] = 0.60; g_start[3] = 0.0;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--live") && i + 1 < argc)
            live = argv[++i];
        else if (!strcmp(argv[i], "--status") && i + 1 < argc)
            status = argv[++i];
        else if (!strcmp(argv[i], "--rate") && i + 1 < argc)
            rate = atof(argv[++i]);
        else if (!strcmp(argv[i], "--serial") && i + 1 < argc)
            serial = argv[++i];
        else if (!strcmp(argv[i], "--record") && i + 1 < argc)
            rec = argv[++i];
        else if (!strcmp(argv[i], "--control") && i + 1 < argc)
            g_control = argv[++i];
        else if (!strcmp(argv[i], "--mode") && i + 1 < argc)
            g_view = strcmp(argv[++i], "app") != 0;
        else if (!strcmp(argv[i], "--start") && i + 1 < argc) {
            if (sscanf(argv[++i], "%lf,%lf,%lf,%lf", &g_start[0], &g_start[1], &g_start[2], &g_start[3]) != 4) {
                fprintf(stderr, "psl-simdrive: --start x,y,z,yaw_deg\n");
                return 2;
            }
        } else {
            fprintf(stderr, "usage: psl-simdrive --live <socket> | --serial <port> [--status <file>] [--start x,y,z,yaw_deg] "
                            "[--mode view|app] [--rate <Hz>] [--record <file>] [--control <socket>]\n");
            return 2;
        }
    }
    if ((!live && !serial) || rate < 10.0 || rate > 2000.0) {
        fprintf(stderr, "psl-simdrive: --live or --serial is required, --rate must be 10..2000\n");
        return 2;
    }
    if (g_control && strlen(g_control) >= sizeof(((struct sockaddr_un *)0)->sun_path)) {
        fprintf(stderr, "psl-simdrive: --control: path too long\n");
        return 2;
    }
    g_model = serial != NULL;
    if (rec && !(g_rec = fopen(rec, "w"))) {
        fprintf(stderr, "psl-simdrive: %s: %s\n", rec, strerror(errno));
        return 1;
    }
    if (g_rec)
        fprintf(g_rec, "# psl-simdrive record 1 start_ns=%lld mode=%s\n", now_ns(), g_view ? "view" : "app");
    reset_pose();
    signal(SIGTERM, on_stop);
    signal(SIGINT, on_stop);

    int s = -1, port = -1;
    struct sockaddr_un to = { .sun_family = AF_UNIX };
    if (live) {
        s = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
        if (s < 0 || strlen(live) >= sizeof to.sun_path) {
            fprintf(stderr, "psl-simdrive: socket\n");
            return 1;
        }
        strcpy(to.sun_path, live);
    }
    if (serial) {
        /* the port appears when virtio_console binds; wait a little for it */
        for (int i = 0; i < 300 && port < 0 && !g_stop; i++) {
            port = open(serial, O_WRONLY | O_NONBLOCK | O_CLOEXEC);
            if (port < 0)
                usleep(100000);
        }
        if (port < 0) {
            fprintf(stderr, "psl-simdrive: %s: %s\n", serial, strerror(errno));
            return 1;
        }
    }
    printf("psl-simdrive: %s %s, %.0f Hz, start %.2f,%.2f,%.2f yaw %.0f, mode %s; F1 switches view/app, "
           "F2 controller/eyes and hand\n",
           live ? "live" : "serial", live ? live : serial, rate, g_start[0], g_start[1], g_start[2], g_start[3],
           g_view ? "view" : "app");
    fflush(stdout);

    const int period_ms = (int)(1000.0 / rate) > 0 ? (int)(1000.0 / rate) : 1;
    double last = now_s(), last_scan = 0.0, last_status = 0.0;
    uint32_t seq = 0;
    uint64_t send_err = 0;
    while (!g_stop) {
        const double t = now_s();
        if (t - last_scan > 2.0) {      /* devices can appear after us (mdev, late virtio probe) */
            scan_devices();
            last_scan = t;
        }
        struct pollfd pf[MAX_DEV];
        for (int i = 0; i < g_ndev; i++)
            pf[i] = (struct pollfd){ g_dev[i].fd, POLLIN, 0 };
        poll(pf, (nfds_t)g_ndev, period_ms);
        for (int i = 0; i < g_ndev; i++) {
            if (!(pf[i].revents & POLLIN))
                continue;
            struct input_event ev[64];
            ssize_t r;
            while ((r = read(g_dev[i].fd, ev, sizeof ev)) > 0)
                for (size_t k = 0; k < (size_t)r / sizeof ev[0]; k++) {
                    record(&g_dev[i], &ev[k]);
                    handle(&ev[k]);
                }
        }
        const double t2 = now_s();
        step(t2 - last);
        step_control(t2);
        last = t2;
        struct sim_live m;
        fill(&m, ++seq);
        if (s >= 0 && sendto(s, &m, sizeof m, 0, (struct sockaddr *)&to, sizeof to) != (ssize_t)sizeof m &&
            send_err++ == 0)
            fprintf(stderr, "psl-simdrive: send to %s: %s (copro-sim not up yet?)\n", live, strerror(errno));
        /* a full port (host end not reading yet) drops the record: the next one carries the newest state */
        if (port >= 0 && write(port, &m, sizeof m) != (ssize_t)sizeof m && send_err++ == 0)
            fprintf(stderr, "psl-simdrive: write to %s: %s\n", serial, strerror(errno));
        if (t2 - last_status > 0.1) {
            if (g_rec)
                fflush(g_rec);
            write_status(status, seq);
            last_status = t2;
        }
    }
    grab_all(0);
    if (g_rec)
        fclose(g_rec);
    printf("psl-simdrive: stop (messages %u, send errors %llu, events %llu)\n", seq, (unsigned long long)send_err,
           (unsigned long long)g_events);
    return 0;
}
