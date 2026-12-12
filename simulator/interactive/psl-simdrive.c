/* psl-simdrive: mouse and keyboard -> simulated headset, for the interactive simulator (M5.5).
 *
 * Runs in the guest (root). Reads the guest's keyboard and mouse (the virtio input devices QEMU
 * feeds from the host window) and sends the head pose, the right controller and the gaze to
 * copro-sim's live socket (struct sim_live, monado/pico-swan/sim/sim.c, COPRO_SIM_LIVE).
 *
 * Two modes, switched with F1 (or the middle mouse button):
 *   view  the keyboard and mouse are grabbed (EVIOCGRAB), the desktop does not see them.
 *         Mouse: turn the head. W A S D: move, E / Q: up / down, Shift: faster.
 *         Left button: right controller trigger (the controller ray is the view ray, so pointing
 *         at a window and holding the button grabs it). Right button: squeeze.
 *         R: back to the start pose.
 *   app   nothing is grabbed: the desktop (sway) gets the keyboard and mouse as usual, the head
 *         stays where it was.
 * The head starts in view mode at the start pose. Releasing the mouse to macOS is QEMU's
 * business (Ctrl+Option+G in the Cocoa window), not this program's.
 *
 * usage: psl-simdrive --live <socket> | --serial <port> [--status <file>] [--start x,y,z,yaw_deg]
 *                     [--mode view|app] [--rate <Hz>] [--record <file>]
 * --live: copro-sim's datagram socket (fast mode). --serial: a virtio-serial port
 * (/dev/virtio-ports/psl.live) whose host end the launcher connects to the Vivian model's
 * sim-live chardev (full mode); the same 160-byte records, written back to back.
 * --record: every key, button and motion event read from any device, in either mode, one line each
 * "<CLOCK_MONOTONIC ns> <k|m> <type> <code> <value>" (k keyboard, m mouse; no EV_SYN). The host
 * launcher replays such a file through QMP to repeat a session (launch.py replay).
 * Status (rewritten about 10 times a second): one line "mode=… seq=… head=x,y,z yaw=… pitch=…
 * trigger=… squeeze=… keyboards=… mice=… events=… switches=… last_input_ns=…" (CLOCK_MONOTONIC of the last
 * mouse motion applied to the head), for tests and for the host launcher.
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

struct dev { int fd; char path[300]; char name[96]; int keyboard, mouse, grabbed; };
static struct dev g_dev[MAX_DEV];
static int g_ndev;
static volatile sig_atomic_t g_stop;

static int g_view = 1;                  /* 1 view mode, 0 app mode */
static double g_pos[3], g_yaw, g_pitch, g_start[4];
static int g_keys[KEY_MAX + 1];
static float g_trigger, g_squeeze;
static uint64_t g_events, g_switches;
static long long g_last_input_ns;       /* CLOCK_MONOTONIC of the last event that changed the head (latency tests) */
static FILE *g_rec;                     /* --record */
static uint64_t g_recorded;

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
    memset(g_keys, 0, sizeof g_keys);   /* keys held across the switch must not keep moving the head */
    g_trigger = g_squeeze = 0.0f;
    grab_all(view);
    printf("psl-simdrive: mode %s\n", view ? "view" : "app");
    fflush(stdout);
}

static void reset_pose(void)
{
    g_pos[0] = g_start[0]; g_pos[1] = g_start[1]; g_pos[2] = g_start[2];
    g_yaw = g_start[3] * DEG;
    g_pitch = 0.0;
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
        if (!g_view)
            return;
        if (ev->code <= KEY_MAX)
            g_keys[ev->code] = down;
        if (ev->code == BTN_LEFT)
            g_trigger = down ? 1.0f : 0.0f;
        else if (ev->code == BTN_RIGHT)
            g_squeeze = down ? 1.0f : 0.0f;
        else if (ev->code == KEY_R && ev->value == 1)
            reset_pose();
    } else if (ev->type == EV_REL && g_view) {
        g_last_input_ns = now_ns();
        if (ev->code == REL_X)
            g_yaw -= ev->value * TURN_PER_COUNT;        /* mouse right -> turn right */
        else if (ev->code == REL_Y) {
            g_pitch -= ev->value * TURN_PER_COUNT;      /* mouse down -> look down */
            if (g_pitch > PITCH_MAX)
                g_pitch = PITCH_MAX;
            if (g_pitch < -PITCH_MAX)
                g_pitch = -PITCH_MAX;
        }
    }
}

static void step(double dt)
{
    if (!g_view)
        return;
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

/* q = q_yaw (about +Y) * q_pitch (about +X); x y z w. */
static void head_quat(double q[4])
{
    const double cy = cos(g_yaw / 2), sy = sin(g_yaw / 2), cp = cos(g_pitch / 2), sp = sin(g_pitch / 2);
    q[0] = cy * sp;
    q[1] = sy * cp;
    q[2] = -sy * sp;
    q[3] = cy * cp;
}

static void fill(struct sim_live *m, uint32_t seq)
{
    memset(m, 0, sizeof *m);
    m->magic = SIM_LIVE_MAGIC;
    m->version = SIM_LIVE_VERSION;
    m->seq = seq;
    m->flags = SIM_LIVE_HEAD | SIM_LIVE_RCTL | SIM_LIVE_GAZE;
    double q[4];
    head_quat(q);
    for (int i = 0; i < 3; i++) {
        m->head_p[i] = g_pos[i];
        m->rctl_p[i] = g_pos[i];        /* the controller ray is the view ray */
    }
    for (int i = 0; i < 4; i++) {
        m->head_q[i] = q[i];
        m->rctl_q[i] = q[i];
    }
    m->trigger = g_trigger;
    m->squeeze = g_squeeze;
    /* The driver derives the trigger click from the analog value (>= 0.7); bit 7 is trigger touch
     * (enum pswan_ctrl_button in the pico_swan driver). */
    m->buttons = g_trigger > 0.0f ? 1u << 7 : 0u;
    m->gaze[2] = 1.0f;                          /* straight ahead */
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
               "events=%llu switches=%llu last_input_ns=%lld recorded=%llu now_ns=%lld\n",
            g_view ? "view" : "app", seq, g_pos[0], g_pos[1], g_pos[2], g_yaw / DEG, g_pitch / DEG, g_trigger,
            g_squeeze, nk, nm, (unsigned long long)g_events, (unsigned long long)g_switches, g_last_input_ns,
            (unsigned long long)g_recorded, now_ns());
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
        else if (!strcmp(argv[i], "--mode") && i + 1 < argc)
            g_view = strcmp(argv[++i], "app") != 0;
        else if (!strcmp(argv[i], "--start") && i + 1 < argc) {
            if (sscanf(argv[++i], "%lf,%lf,%lf,%lf", &g_start[0], &g_start[1], &g_start[2], &g_start[3]) != 4) {
                fprintf(stderr, "psl-simdrive: --start x,y,z,yaw_deg\n");
                return 2;
            }
        } else {
            fprintf(stderr, "usage: psl-simdrive --live <socket> | --serial <port> [--status <file>] [--start x,y,z,yaw_deg] "
                            "[--mode view|app] [--rate <Hz>] [--record <file>]\n");
            return 2;
        }
    }
    if ((!live && !serial) || rate < 10.0 || rate > 2000.0) {
        fprintf(stderr, "psl-simdrive: --live or --serial is required, --rate must be 10..2000\n");
        return 2;
    }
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
    printf("psl-simdrive: %s %s, %.0f Hz, start %.2f,%.2f,%.2f yaw %.0f, mode %s; F1 switches view/app\n",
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
