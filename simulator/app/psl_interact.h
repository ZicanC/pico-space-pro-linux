/* psl_interact.h - interaction rules of the room application: gaze hits and grabs.
 * The same rules as simulator/psl_sim/interact.py (the reference that produces the expected
 * events of a recording); simulator/docs/room-app.md describes them. All poses are in the
 * room frame, doubles, quaternions x y z w. */
#ifndef PSL_INTERACT_H
#define PSL_INTERACT_H

#include <stdint.h>

#define PSL_PINCH_CLOSE_M 0.025
#define PSL_PINCH_OPEN_M 0.045
#define PSL_SQUEEZE_CLOSE 0.7
#define PSL_SQUEEZE_OPEN 0.3
#define PSL_GRAB_MARGIN_M 0.03
#define PSL_GAZE_RANGE_M 10.0
#define PSL_MAX_OBJECTS 32
#define PSL_MAX_FURNITURE 32

enum { PSL_EFF_HAND_LEFT, PSL_EFF_HAND_RIGHT, PSL_EFF_CTRL_LEFT, PSL_EFF_CTRL_RIGHT, PSL_EFF_COUNT };
extern const char *const psl_effector_names[PSL_EFF_COUNT];
/* Devices whose tracking is watched, in the order their lost / found events are reported:
 * head, gaze, then the four effectors. */
enum { PSL_DEV_HEAD, PSL_DEV_GAZE, PSL_DEV_EFFECTOR0, PSL_DEV_COUNT = PSL_DEV_EFFECTOR0 + PSL_EFF_COUNT };
extern const char *const psl_device_names[PSL_DEV_COUNT];

struct psl_pose { double p[3], q[4]; };

struct psl_object {
    char id[32];
    struct psl_pose pose;
    double half[3];
    int grabbable;
    int held_by;                /* effector index or -1 */
};

struct psl_box { double center[3], half[3], q[4]; };

/* One effector in one frame. grip: thumb-index distance (hands) or squeeze value (controllers). */
struct psl_effector { int tracked; struct psl_pose pose; double grip; };

enum psl_event_type { PSL_EV_GRAB, PSL_EV_RELEASE, PSL_EV_GAZE_ENTER, PSL_EV_GAZE_LEAVE, PSL_EV_TRACKING_LOST,
                      PSL_EV_TRACKING_FOUND, PSL_EV_HAPTIC, PSL_EV_IPD_CHANGE };
struct psl_event {
    enum psl_event_type type;
    int object;                 /* grab / release / gaze: index into objects; tracking: device index; else -1 */
    int by;                     /* grab / release / haptic: effector index; else -1 */
    struct psl_pose pose;       /* release: where the object was left */
    double value;               /* ipd_change: the new distance in metres */
};

struct psl_interaction {
    struct psl_object objects[PSL_MAX_OBJECTS];
    int n_objects;
    struct psl_box furniture[PSL_MAX_FURNITURE];
    int n_furniture;
    struct { int closed, held; struct psl_pose rel; } eff[PSL_EFF_COUNT];
    int gaze_object;            /* -1 none */
    int valid[PSL_DEV_COUNT];   /* -1 not seen yet */
    double ipd;                 /* < 0 not seen yet */
};

void psl_interaction_init(struct psl_interaction *it);
/* gaze: origin[3] and direction[3], or NULL when there is no valid gaze. ipd: distance between
 * the eyes in metres rounded to 0.1 mm, negative when unknown. Writes at most `cap` events,
 * returns how many this frame produced. */
int psl_interaction_step(struct psl_interaction *it, int head_valid, const double *gaze_origin,
                         const double *gaze_dir, const struct psl_effector eff[PSL_EFF_COUNT], double ipd,
                         struct psl_event *out, int cap);

void psl_qrot(const double q[4], const double v[3], double out[3]);
void psl_qrot_inv(const double q[4], const double v[3], double out[3]);
void psl_qmul(const double a[4], const double b[4], double out[4]);

#ifdef PSL_INTERACT_IMPLEMENTATION
#include <math.h>
#include <string.h>

const char *const psl_effector_names[PSL_EFF_COUNT] = { "hand_left", "hand_right", "ctrl_left", "ctrl_right" };
const char *const psl_device_names[PSL_DEV_COUNT] = { "head", "gaze", "hand_left", "hand_right", "ctrl_left",
                                                      "ctrl_right" };

void psl_qrot(const double q[4], const double v[3], double out[3])
{
    const double u[3] = { q[0], q[1], q[2] }, w = q[3];
    const double c1[3] = { u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0] };
    const double c2[3] = { u[1] * c1[2] - u[2] * c1[1], u[2] * c1[0] - u[0] * c1[2], u[0] * c1[1] - u[1] * c1[0] };
    for (int i = 0; i < 3; i++)
        out[i] = v[i] + 2.0 * (w * c1[i] + c2[i]);
}

void psl_qrot_inv(const double q[4], const double v[3], double out[3])
{
    const double c[4] = { -q[0], -q[1], -q[2], q[3] };
    psl_qrot(c, v, out);
}

void psl_qmul(const double a[4], const double b[4], double out[4])
{
    const double r[4] = { a[3] * b[0] + a[0] * b[3] + a[1] * b[2] - a[2] * b[1],
                          a[3] * b[1] - a[0] * b[2] + a[1] * b[3] + a[2] * b[0],
                          a[3] * b[2] + a[0] * b[1] - a[1] * b[0] + a[2] * b[3],
                          a[3] * b[3] - a[0] * b[0] - a[1] * b[1] - a[2] * b[2] };
    memcpy(out, r, sizeof r);
}

static void psl_pose_mul(const struct psl_pose *a, const struct psl_pose *b, struct psl_pose *out)
{
    struct psl_pose r;
    psl_qrot(a->q, b->p, r.p);
    for (int i = 0; i < 3; i++)
        r.p[i] += a->p[i];
    psl_qmul(a->q, b->q, r.q);
    *out = r;
}

static void psl_pose_inv(const struct psl_pose *a, struct psl_pose *out)
{
    struct psl_pose r;
    r.q[0] = -a->q[0]; r.q[1] = -a->q[1]; r.q[2] = -a->q[2]; r.q[3] = a->q[3];
    psl_qrot(r.q, a->p, r.p);
    for (int i = 0; i < 3; i++)
        r.p[i] = -r.p[i];
    *out = r;
}

/* Distance along the ray to an oriented box, or a negative number when it misses. */
static double psl_ray_box(const double origin[3], const double dir[3], const double center[3],
                          const double half[3], const double q[4])
{
    double rel[3] = { origin[0] - center[0], origin[1] - center[1], origin[2] - center[2] }, o[3], d[3];
    psl_qrot_inv(q, rel, o);
    psl_qrot_inv(q, dir, d);
    double tmin = 0.0, tmax = PSL_GAZE_RANGE_M;
    for (int i = 0; i < 3; i++) {
        if (fabs(d[i]) < 1e-12) {
            if (fabs(o[i]) > half[i])
                return -1.0;
            continue;
        }
        double t1 = (-half[i] - o[i]) / d[i], t2 = (half[i] - o[i]) / d[i];
        if (t1 > t2) {
            const double t = t1;
            t1 = t2;
            t2 = t;
        }
        if (t1 > tmin)
            tmin = t1;
        if (t2 < tmax)
            tmax = t2;
        if (tmin > tmax)
            return -1.0;
    }
    return tmin;
}

void psl_interaction_init(struct psl_interaction *it)
{
    memset(it, 0, sizeof *it);
    it->gaze_object = -1;
    it->ipd = -1.0;
    for (int i = 0; i < PSL_EFF_COUNT; i++)
        it->eff[i].held = -1;
    for (int i = 0; i < PSL_DEV_COUNT; i++)
        it->valid[i] = -1;
}

int psl_interaction_step(struct psl_interaction *it, int head_valid, const double *gaze_origin,
                         const double *gaze_dir, const struct psl_effector eff[PSL_EFF_COUNT], double ipd,
                         struct psl_event *out, int cap)
{
    int n = 0;
    for (int d = 0; d < PSL_DEV_COUNT; d++) {
        const int now = d == PSL_DEV_HEAD ? head_valid != 0 : d == PSL_DEV_GAZE ? gaze_origin && gaze_dir
                                                            : eff[d - PSL_DEV_EFFECTOR0].tracked != 0;
        if (it->valid[d] >= 0 && it->valid[d] != now && n < cap)
            out[n++] = (struct psl_event){ .type = now ? PSL_EV_TRACKING_FOUND : PSL_EV_TRACKING_LOST, .object = d,
                                           .by = -1 };
        it->valid[d] = now;
    }
    for (int e = 0; e < PSL_EFF_COUNT; e++) {
        const struct psl_effector *x = &eff[e];
        const int hand = e == PSL_EFF_HAND_LEFT || e == PSL_EFF_HAND_RIGHT;
        int closed = 0;
        if (x->tracked) {
            closed = it->eff[e].closed;
            if (hand) {
                if (!closed && x->grip < PSL_PINCH_CLOSE_M)
                    closed = 1;
                else if (closed && x->grip > PSL_PINCH_OPEN_M)
                    closed = 0;
            } else {
                if (!closed && x->grip >= PSL_SQUEEZE_CLOSE)
                    closed = 1;
                else if (closed && x->grip < PSL_SQUEEZE_OPEN)
                    closed = 0;
            }
        }
        if (it->eff[e].held >= 0 && x->tracked)
            psl_pose_mul(&x->pose, &it->eff[e].rel, &it->objects[it->eff[e].held].pose);
        if (closed && !it->eff[e].closed && it->eff[e].held < 0) {
            int best = -1;
            double best_dist = 0.0;
            for (int i = 0; i < it->n_objects; i++) {
                const struct psl_object *o = &it->objects[i];
                if (!o->grabbable || o->held_by >= 0)
                    continue;
                double rel[3] = { x->pose.p[0] - o->pose.p[0], x->pose.p[1] - o->pose.p[1],
                                  x->pose.p[2] - o->pose.p[2] }, local[3];
                psl_qrot_inv(o->pose.q, rel, local);
                if (fabs(local[0]) > o->half[0] + PSL_GRAB_MARGIN_M || fabs(local[1]) > o->half[1] + PSL_GRAB_MARGIN_M ||
                    fabs(local[2]) > o->half[2] + PSL_GRAB_MARGIN_M)
                    continue;
                const double dist = sqrt(local[0] * local[0] + local[1] * local[1] + local[2] * local[2]);
                if (best < 0 || dist < best_dist) {
                    best = i;
                    best_dist = dist;
                }
            }
            if (best >= 0) {
                struct psl_pose inv;
                it->objects[best].held_by = e;
                it->eff[e].held = best;
                psl_pose_inv(&x->pose, &inv);
                psl_pose_mul(&inv, &it->objects[best].pose, &it->eff[e].rel);
                if (n < cap)
                    out[n++] = (struct psl_event){ .type = PSL_EV_GRAB, .object = best, .by = e };
                if (!hand && n < cap)       /* a controller confirms the grab with a pulse */
                    out[n++] = (struct psl_event){ .type = PSL_EV_HAPTIC, .object = -1, .by = e };
            }
        } else if (!closed && it->eff[e].held >= 0) {
            const int o = it->eff[e].held;
            it->objects[o].held_by = -1;
            it->eff[e].held = -1;
            if (n < cap)
                out[n++] = (struct psl_event){ .type = PSL_EV_RELEASE, .object = o, .by = e,
                                               .pose = it->objects[o].pose };
        }
        it->eff[e].closed = closed;
    }

    int hit = -1;
    if (gaze_origin && gaze_dir) {
        double best_t = 0.0;
        for (int i = 0; i < it->n_objects; i++) {
            const struct psl_object *o = &it->objects[i];
            const double d = psl_ray_box(gaze_origin, gaze_dir, o->pose.p, o->half, o->pose.q);
            if (d >= 0.0 && (hit < 0 || d < best_t)) {
                best_t = d;
                hit = i;
            }
        }
        for (int i = 0; hit >= 0 && i < it->n_furniture; i++) {
            const struct psl_box *b = &it->furniture[i];
            const double d = psl_ray_box(gaze_origin, gaze_dir, b->center, b->half, b->q);
            if (d >= 0.0 && d < best_t - 1e-9)
                hit = -1;
        }
    }
    if (hit != it->gaze_object) {
        if (it->gaze_object >= 0 && n < cap)
            out[n++] = (struct psl_event){ .type = PSL_EV_GAZE_LEAVE, .object = it->gaze_object, .by = -1 };
        if (hit >= 0 && n < cap)
            out[n++] = (struct psl_event){ .type = PSL_EV_GAZE_ENTER, .object = hit, .by = -1 };
        it->gaze_object = hit;
    }
    if (ipd >= 0.0) {
        if (it->ipd >= 0.0 && ipd != it->ipd && n < cap)
            out[n++] = (struct psl_event){ .type = PSL_EV_IPD_CHANGE, .object = -1, .by = -1, .value = ipd };
        it->ipd = ipd;
    }
    return n;
}
#endif /* PSL_INTERACT_IMPLEMENTATION */
#endif /* PSL_INTERACT_H */
