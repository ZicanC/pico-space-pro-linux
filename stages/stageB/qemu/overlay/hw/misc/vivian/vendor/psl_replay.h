/* psl_replay.h - read a replay pack (the input streams of a recording) in a coprocessor
 * back end. Single header, C99, no dependencies beyond libc; little-endian hosts only.
 *
 * The pack is written by `psl-sim record` / `psl-sim pack` (simulator/psl_sim/pack.py); layout
 * and the rules a back end follows when it plays one are in simulator/docs/backend-replay.md.
 *
 * All values are simulator truth in the conventions of docs/simulator/conventions.md:
 * room frame right-handed, +Y up, -Z forward, metres; quaternions x y z w; times in
 * nanoseconds of simulation time. Converting to the axes and layouts of the coprocessor
 * queues is the back end's job.
 *
 * Define PSL_REPLAY_IMPLEMENTATION in one translation unit before including this file.
 */
#ifndef PSL_REPLAY_H
#define PSL_REPLAY_H

#include <stddef.h>
#include <stdint.h>

#define PSL_REPLAY_MAGIC "PSLRPLY1"
#define PSL_REPLAY_VERSION 1u

enum psl_replay_stream {
    PSL_REPLAY_HEAD = 1,
    PSL_REPLAY_IMU = 2,
    PSL_REPLAY_GAZE = 3,
    PSL_REPLAY_HANDS = 4,
    PSL_REPLAY_CONTROLLERS = 5,
    PSL_REPLAY_SCENARIO = 6,
    PSL_REPLAY_STREAM_MAX = 8,
};

enum psl_replay_advance {
    PSL_REPLAY_ADVANCE_FRAME = 0,    /* simulation time moves one frame interval per step */
    PSL_REPLAY_ADVANCE_REALTIME = 1, /* simulation time follows the guest clock */
};

/* Head pose in the room frame. w / dw: angular velocity / acceleration in the room frame.
 * tracked 0: head tracking is lost (the pose is still the true one). */
struct psl_replay_head {
    int64_t t;
    double p[3], q[4], v[3], w[3], a[3], dw[3];
    uint32_t tracked, reserved;
};

/* IMU sample in the headset frame: specific force (m/s^2, +9.80665 on +Y at rest), rad/s. */
struct psl_replay_imu {
    int64_t t;
    double acc[3], gyro[3];
};

/* Gaze direction in the headset frame (unit vector, -Z is straight ahead). */
struct psl_replay_gaze {
    int64_t t;
    double dir[3];
    uint32_t valid, reserved;
};

#define PSL_REPLAY_HAND_JOINTS 26
/* Poses are p[3] then q[4], room frame. joints: OpenXR XR_HAND_JOINT_* order. */
struct psl_replay_hand {
    uint32_t tracked, reserved;
    double pinch;                       /* 0 open .. 1 thumb and index tips touching */
    double wrist[7];
    double joints[PSL_REPLAY_HAND_JOINTS][7];
};
struct psl_replay_hands {
    int64_t t;
    struct psl_replay_hand hand[2];     /* 0 left, 1 right */
};

/* Button bits, in the order of psl_sim.recording.BUTTONS. */
#define PSL_REPLAY_BTN_PRIMARY (1u << 0)
#define PSL_REPLAY_BTN_SECONDARY (1u << 1)
#define PSL_REPLAY_BTN_MENU (1u << 2)
#define PSL_REPLAY_BTN_SYSTEM (1u << 3)
#define PSL_REPLAY_BTN_THUMBSTICK (1u << 4)
#define PSL_REPLAY_BTN_PRIMARY_TOUCH (1u << 5)
#define PSL_REPLAY_BTN_SECONDARY_TOUCH (1u << 6)
#define PSL_REPLAY_BTN_TRIGGER_TOUCH (1u << 7)
#define PSL_REPLAY_BTN_THUMBSTICK_TOUCH (1u << 8)

/* Controller grip pose, velocities in the room frame. flags: PSL_REPLAY_CTRL_*. A
 * controller that is not connected reports nothing at all (no pose, buttons or axes). */
#define PSL_REPLAY_CTRL_TRACKED 1u
#define PSL_REPLAY_CTRL_CONNECTED 2u
struct psl_replay_controller {
    uint32_t flags, buttons;
    double p[3], q[4], v[3], w[3];
    double trigger, squeeze, stick[2];
};
struct psl_replay_controllers {
    int64_t t;
    struct psl_replay_controller ctrl[2]; /* 0 left, 1 right */
};

/* Scheduled environment events. An event takes effect in the first frame whose simulation
 * time is not before the event's time (see simulator/docs/backend-replay.md, section 3). */
enum psl_replay_scenario_code {
    PSL_REPLAY_EV_THERMAL = 1,   /* value: temperature the IMU reports from now on, degrees C */
    PSL_REPLAY_EV_THROTTLE = 2,  /* value: refresh the tracking queues only every value-th frame */
    PSL_REPLAY_EV_IPD = 3,       /* value: hardware interpupillary distance, millimetres */
    PSL_REPLAY_EV_SLEEP = 4,     /* marker: the headset goes to sleep */
    PSL_REPLAY_EV_WAKE = 5,      /* marker: the headset wakes up */
};
struct psl_replay_scenario {
    int64_t t;
    uint32_t code, reserved;
    double value[2];
};

struct psl_replay {
    const uint8_t *data;
    size_t size;
    int mapped;
    uint32_t advance;
    uint64_t frame_interval_ns, frames, duration_ns;
    uint8_t inputs_sha256[32];
    struct {
        uint32_t rec_size;
        uint64_t count;
        const uint8_t *base;
    } s[PSL_REPLAY_STREAM_MAX];
};

/* Map a pack file read-only. 0 or a negative errno. */
int psl_replay_open(struct psl_replay *r, const char *path);
/* Use a pack that is already in memory (it must stay valid). 0 or -EINVAL. */
int psl_replay_attach(struct psl_replay *r, const void *data, size_t size);
void psl_replay_close(struct psl_replay *r);

static inline uint64_t psl_replay_count(const struct psl_replay *r, int stream)
{
    return stream > 0 && stream < PSL_REPLAY_STREAM_MAX ? r->s[stream].count : 0;
}

/* Record i of a stream (cast to the matching struct), NULL when out of range. */
static inline const void *psl_replay_record(const struct psl_replay *r, int stream, uint64_t i)
{
    return i < psl_replay_count(r, stream) ? r->s[stream].base + i * r->s[stream].rec_size : NULL;
}

static inline int64_t psl_replay_time(const struct psl_replay *r, int stream, uint64_t i)
{
    int64_t t;
    __builtin_memcpy(&t, r->s[stream].base + i * r->s[stream].rec_size, 8);
    return t;
}

/* Number of records of a stream with t <= t_ns, i.e. the index after the newest one that
 * exists at simulation time t_ns (0: none yet). */
uint64_t psl_replay_upto(const struct psl_replay *r, int stream, int64_t t_ns);

/* Simulation time of display frame `frame` (1-based): (frame - 1) * frame interval. */
static inline int64_t psl_replay_frame_time(const struct psl_replay *r, uint64_t frame)
{
    return (int64_t)((frame - 1) * r->frame_interval_ns);
}

/* ---- truth -> coprocessor queue values --------------------------------------------------
 * Every back end must produce the same bytes from the same recording, so the arithmetic is
 * here and not in the back ends. The functions are compiled with floating-point contraction
 * off (no fused multiply-add), which makes the results independent of compiler and
 * optimisation level. What the values mean on the wire is the pico_swan driver's current
 * reading of the queue formats (static analysis, not verified on hardware). */

/* Head or controller kinematics in the RAW queue basis: raw = (y, -x, z) of the room-frame
 * vector; quaternion as stored (w x y z); angular velocity / acceleration in the body frame. */
struct psl_replay_raw {
    double pos[3], quat_wxyz[4], lin_vel[3], lin_acc[3], ang_vel[3], ang_acc[3];
};
/* a and dw_room may be NULL (zero). */
void psl_replay_to_raw(const double p[3], const double q[4], const double v[3], const double w_room[3],
                       const double a[3], const double dw_room[3], struct psl_replay_raw *out);

/* Room-frame pose (p[3] then q[4]) relative to the head pose of the same simulation time,
 * single precision, as the hand queue carries it: out_q x y z w, out_p. */
void psl_replay_rel_posef(const struct psl_replay_head *head, const double pose[7], float out_q[4], float out_p[3]);

/* Gaze direction in the headset-fixed frame with +z forward that the eye queue is read as. */
void psl_replay_gaze_wire(const struct psl_replay_gaze *g, float out[3]);

#ifdef PSL_REPLAY_IMPLEMENTATION
#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

_Static_assert(sizeof(struct psl_replay_head) == 168, "head record");
_Static_assert(sizeof(struct psl_replay_imu) == 56, "imu record");
_Static_assert(sizeof(struct psl_replay_gaze) == 40, "gaze record");
_Static_assert(sizeof(struct psl_replay_hands) == 3064, "hands record");
_Static_assert(sizeof(struct psl_replay_controllers) == 296, "controllers record");
_Static_assert(sizeof(struct psl_replay_scenario) == 32, "scenario record");

static uint32_t psl_replay_u32(const uint8_t *p) { uint32_t v; memcpy(&v, p, 4); return v; }
static uint64_t psl_replay_u64(const uint8_t *p) { uint64_t v; memcpy(&v, p, 8); return v; }

int psl_replay_attach(struct psl_replay *r, const void *data, size_t size)
{
    static const uint32_t rec_size[PSL_REPLAY_STREAM_MAX] = {
        [PSL_REPLAY_HEAD] = sizeof(struct psl_replay_head),
        [PSL_REPLAY_IMU] = sizeof(struct psl_replay_imu),
        [PSL_REPLAY_GAZE] = sizeof(struct psl_replay_gaze),
        [PSL_REPLAY_HANDS] = sizeof(struct psl_replay_hands),
        [PSL_REPLAY_CONTROLLERS] = sizeof(struct psl_replay_controllers),
        [PSL_REPLAY_SCENARIO] = sizeof(struct psl_replay_scenario),
    };
    const uint8_t *d = data;
    const uint16_t endian = 1;
    memset(r, 0, sizeof *r);
    if (*(const uint8_t *)&endian != 1 || size < 96 || memcmp(d, PSL_REPLAY_MAGIC, 8) != 0 ||
        psl_replay_u32(d + 8) != PSL_REPLAY_VERSION)
        return -EINVAL;
    const uint32_t header_size = psl_replay_u32(d + 12), n = psl_replay_u32(d + 20);
    if (n >= PSL_REPLAY_STREAM_MAX || header_size != 96 + 32 * n || header_size > size)
        return -EINVAL;
    r->data = d;
    r->size = size;
    r->advance = psl_replay_u32(d + 16);
    r->frame_interval_ns = psl_replay_u64(d + 24);
    r->frames = psl_replay_u64(d + 32);
    r->duration_ns = psl_replay_u64(d + 40);
    memcpy(r->inputs_sha256, d + 48, 32);
    if (r->advance > PSL_REPLAY_ADVANCE_REALTIME || r->frame_interval_ns == 0)
        return -EINVAL;
    for (uint32_t i = 0; i < n; i++) {
        const uint8_t *e = d + 96 + 32 * i;
        const uint32_t id = psl_replay_u32(e), rs = psl_replay_u32(e + 4);
        const uint64_t count = psl_replay_u64(e + 8), off = psl_replay_u64(e + 16);
        if (id == 0 || id >= PSL_REPLAY_STREAM_MAX || rec_size[id] == 0 || rs != rec_size[id] ||
            r->s[id].base != NULL || off > size || count > (size - off) / rs)
            return -EINVAL;
        r->s[id].rec_size = rs;
        r->s[id].count = count;
        r->s[id].base = d + off;
        for (uint64_t k = 1; k < count; k++)    /* times must not go backwards */
            if (psl_replay_time(r, (int)id, k) < psl_replay_time(r, (int)id, k - 1))
                return -EINVAL;
    }
    return 0;
}

int psl_replay_open(struct psl_replay *r, const char *path)
{
    struct stat st;
    memset(r, 0, sizeof *r);
    int fd = open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return -errno;
    if (fstat(fd, &st) != 0 || st.st_size < 96) {
        close(fd);
        return -EINVAL;
    }
    void *m = mmap(NULL, (size_t)st.st_size, PROT_READ, MAP_PRIVATE, fd, 0);
    close(fd);
    if (m == MAP_FAILED)
        return -ENOMEM;
    int e = psl_replay_attach(r, m, (size_t)st.st_size);
    if (e < 0) {
        munmap(m, (size_t)st.st_size);
        memset(r, 0, sizeof *r);
        return e;
    }
    r->mapped = 1;
    return 0;
}

void psl_replay_close(struct psl_replay *r)
{
    if (r->mapped && r->data)
        munmap((void *)(uintptr_t)r->data, r->size);
    memset(r, 0, sizeof *r);
}

uint64_t psl_replay_upto(const struct psl_replay *r, int stream, int64_t t_ns)
{
    uint64_t lo = 0, hi = psl_replay_count(r, stream);
    while (lo < hi) {
        const uint64_t mid = lo + (hi - lo) / 2;
        if (psl_replay_time(r, stream, mid) <= t_ns)
            lo = mid + 1;
        else
            hi = mid;
    }
    return lo;
}

/* No fused multiply-add in the conversions below, whatever the build flags say. */
#if defined(__clang__)
#pragma clang fp contract(off)
#elif defined(__GNUC__)
#pragma GCC push_options
#pragma GCC optimize("fp-contract=off")
#endif

/* v rotated by q (inverse != 0: by the conjugate). */
static void psl_replay_rot(const double q[4], const double v[3], double out[3], int inverse)
{
    const double s = inverse ? -1.0 : 1.0, u[3] = { s * q[0], s * q[1], s * q[2] }, w = q[3];
    const double c1[3] = { u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0] };
    const double c2[3] = { u[1] * c1[2] - u[2] * c1[1], u[2] * c1[0] - u[0] * c1[2], u[0] * c1[1] - u[1] * c1[0] };
    for (int i = 0; i < 3; i++)
        out[i] = v[i] + 2.0 * (w * c1[i] + c2[i]);
}

static void psl_replay_basis(const double a[3], double out[3])
{
    out[0] = a[1];
    out[1] = -a[0];
    out[2] = a[2];
}

void psl_replay_to_raw(const double p[3], const double q[4], const double v[3], const double w_room[3],
                       const double a[3], const double dw_room[3], struct psl_replay_raw *out)
{
    static const double zero[3] = { 0.0, 0.0, 0.0 };
    double body[3];
    psl_replay_basis(p, out->pos);
    out->quat_wxyz[0] = q[3];
    psl_replay_basis(q, out->quat_wxyz + 1);
    psl_replay_basis(v, out->lin_vel);
    psl_replay_basis(a ? a : zero, out->lin_acc);
    psl_replay_rot(q, w_room, body, 1);
    psl_replay_basis(body, out->ang_vel);
    psl_replay_rot(q, dw_room ? dw_room : zero, body, 1);
    psl_replay_basis(body, out->ang_acc);
}

void psl_replay_rel_posef(const struct psl_replay_head *head, const double pose[7], float out_q[4], float out_p[3])
{
    const double d[3] = { pose[0] - head->p[0], pose[1] - head->p[1], pose[2] - head->p[2] };
    double rel[3];
    psl_replay_rot(head->q, d, rel, 1);
    const double *b = pose + 3;                 /* conj(head) * pose */
    const double ax = -head->q[0], ay = -head->q[1], az = -head->q[2], aw = head->q[3];
    out_q[0] = (float)(aw * b[0] + ax * b[3] + ay * b[2] - az * b[1]);
    out_q[1] = (float)(aw * b[1] - ax * b[2] + ay * b[3] + az * b[0]);
    out_q[2] = (float)(aw * b[2] + ax * b[1] - ay * b[0] + az * b[3]);
    out_q[3] = (float)(aw * b[3] - ax * b[0] - ay * b[1] - az * b[2]);
    for (int i = 0; i < 3; i++)
        out_p[i] = (float)rel[i];
}

void psl_replay_gaze_wire(const struct psl_replay_gaze *g, float out[3])
{
    out[0] = (float)g->dir[0];
    out[1] = (float)g->dir[1];
    out[2] = (float)-g->dir[2];
}

#if !defined(__clang__) && defined(__GNUC__)
#pragma GCC pop_options
#endif
#endif /* PSL_REPLAY_IMPLEMENTATION */
#endif /* PSL_REPLAY_H */
