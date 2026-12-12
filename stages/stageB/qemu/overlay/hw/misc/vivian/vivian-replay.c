/* SPDX-License-Identifier: GPL-2.0-or-later */
/*
 * Vivian endpoint model: replay of a simulator recording (M4).
 * Rules: simulator/docs/backend-replay.md. Other back end that follows them:
 * copro-sim (monado/pico-swan/sim/sim.c, "recording replay"). Interface notes
 * and the differences between the two back ends: docs/m4-replay.md.
 *
 * The truth-to-queue arithmetic is NOT here: it comes from the simulator
 * session's psl_replay.h (vendor/, read-only copy), which compiles with
 * floating-point contraction off so both back ends produce the same bytes.
 */

#include "qemu/osdep.h"
#include "qemu/timer.h"
#include "qapi/error.h"
#include "vivian-ep.h"
#include "vivian-replay.h"
#include "vivian-lq.h"
#include "vivian-log.h"
#include "vivian-hooks.h"
#include "vivian-svc-sensor.h"
#include "vivian-svc-tracking.h"

#define PSL_REPLAY_IMPLEMENTATION
#include "vendor/psl_replay.h"
#include "vendor/psl_simclock.h"

/* Element sizes the replayed elements need (backend-replay.md section 2 and
 * sim.c; EXPERIMENTAL - the create request's own size field has never been
 * decoded, so these come from the driver's reading of the formats). */
#define RP_ESZ_CON      0x300
#define RP_ESZ_HAND     0x1348
#define RP_ESZ_EYE      0x480
#define RP_ESZ_SIMCTRL  0x40

/*
 * Live input (M5.6, interactive simulator full mode): property sim-live names a chardev
 * that carries struct sim_live records, the datagram copro-sim takes on COPRO_SIM_LIVE
 * (monado/pico-swan/sim/sim.c; little-endian, naturally aligned, 160 bytes). The guest's
 * input bridge (simulator/interactive/psl-simdrive.c) writes them to a virtio-serial port
 * whose chardev the launcher connects to this one. Not a vendor interface: the simulator
 * invents the whole path, as it does for copro-sim.
 */
#define RP_LIVE_SIZE    160
#define RP_LIVE_MAGIC   0x564c5350u     /* "PSLV" */
#define RP_LIVE_VERSION 1u
#define RP_LIVE_HEAD    0x1u
#define RP_LIVE_RCTL    0x2u

struct VivianReplay {
    VivianEPState *s;
    bool loaded;
    struct psl_replay rp;
    uint64_t frame;                 /* display frame current, 0 = none yet */
    int64_t epoch;                  /* realtime packs: virtual time of sim 0 */
    uint64_t done[PSL_REPLAY_STREAM_MAX];
    uint64_t imu_sent, imu_dropped;  /* sensor events that landed / did not */
    uint64_t steps, outputs, elems;
    /* scheduled events (scenario stream) */
    float temperature;              /* 30.0 as copro-sim starts */
    uint64_t throttle;              /* refresh the tracking queues every Nth */
    uint32_t ipd_um;
    bool asleep;
    uint64_t pub_frame;
    int64_t pub_time;
    QEMUTimer *tick;                /* realtime packs only */
    /* live input (sim-live): the newest records and the ones before them */
    bool live;
    uint8_t lbuf[RP_LIVE_SIZE];
    size_t lfill;
    bool lhave;
    struct psl_replay_head lhead, lhead_prev;
    struct psl_replay_controllers lctrl, lctrl_prev;
    uint32_t lseq;
    int64_t lrecv;                  /* virtual time of the newest record */
    uint64_t lmsgs, lbad, lticks;
    QEMUTimer *ltick;
};

static void rp_put64(uint8_t *p, uint64_t v) { stq_le_p(p, v); }
static void rp_put32(uint8_t *p, uint32_t v) { stl_le_p(p, v); }

static void rp_putf64(uint8_t *p, double v)
{
    uint64_t u;

    memcpy(&u, &v, sizeof(u));
    stq_le_p(p, u);
}

static void rp_putf32(uint8_t *p, float v)
{
    uint32_t u;

    memcpy(&u, &v, sizeof(u));
    stl_le_p(p, u);
}

static bool rp_frame_mode(VivianReplay *rp)
{
    return rp->loaded && rp->rp.advance == PSL_REPLAY_ADVANCE_FRAME;
}

/*
 * The Vivian-clock timestamp of simulation time t. Frame-stepped packs:
 * t + 1 s, so no element ever carries 0 (the driver reads 0 as "no data").
 * Realtime packs: QEMU's virtual clock, not the host's CLOCK_MONOTONIC that
 * copro-sim uses - inside an emulator the virtual clock is the one the guest
 * shares (docs/m4-replay.md).
 */
static int64_t rp_viv(VivianReplay *rp, int64_t t)
{
    return rp_frame_mode(rp) ? t + PSL_SIM_VIVIAN_BASE_NS : rp->epoch + t;
}

/* six_dof: timestamp, position, quaternion w x y z, all in the RAW basis. */
static void rp_six_dof(uint8_t *p, int64_t viv, const struct psl_replay_raw *r)
{
    unsigned i;

    rp_put64(p, (uint64_t)viv);
    for (i = 0; i < 3; i++) {
        rp_putf64(p + 0x08 + 8 * i, r->pos[i]);
    }
    for (i = 0; i < 4; i++) {
        rp_putf64(p + 0x20 + 8 * i, r->quat_wxyz[i]);
    }
}

static void rp_algo_result(uint8_t *p, const struct psl_replay_raw *cur,
                           int64_t viv, const struct psl_replay_raw *prev,
                           int64_t viv_prev)
{
    unsigned i;

    rp_six_dof(p, viv, cur);
    p[0x40] = 1;                            /* status40 */
    p[0x41] = 1;                            /* confidence */
    rp_six_dof(p + 0x70, viv_prev, prev);
    for (i = 0; i < 3; i++) {
        rp_putf64(p + 0xe0 + 8 * i, cur->lin_vel[i]);
        rp_putf64(p + 0xf8 + 8 * i, cur->lin_acc[i]);
        rp_putf64(p + 0x110 + 8 * i, cur->ang_vel[i]);
        rp_putf64(p + 0x128 + 8 * i, cur->ang_acc[i]);
    }
}

/* posef on the wire: quaternion x y z w then the position, single precision. */
static void rp_posef(uint8_t *p, const float q[4], const float pos[3])
{
    unsigned i;

    for (i = 0; i < 4; i++) {
        rp_putf32(p + 4 * i, q[i]);
    }
    for (i = 0; i < 3; i++) {
        rp_putf32(p + 0x10 + 4 * i, pos[i]);
    }
}

static void rp_rel_posef(uint8_t *out, const struct psl_replay_head *h,
                         const double pose[7])
{
    float q[4], pos[3];

    psl_replay_rel_posef(h, pose, q, pos);
    rp_posef(out, q, pos);
}

/*
 * One element into queue name. The queue must exist and be at least need
 * bytes wide; the element image is e_sz bytes (the queue's own width), so a
 * wider queue keeps its tail zeroed. false when the queue is missing or too
 * narrow - which is a finding, not a fallback: the model never writes a
 * truncated element.
 */
static bool rp_queue_begin(VivianReplay *rp, const char *name, uint32_t need,
                           uint8_t **buf, uint32_t *e_sz)
{
    VivianLqInfo info;

    if (vivian_lq_lookup(rp->s->lq, name, &info) < 0) {
        return false;
    }
    if (info.e_sz < need) {
        VLOG_X(rp->s->log, VIVIAN_STREAM_LQ, "replay",
               "why=narrow-queue name=%s e_sz=0x%x need=0x%x", name,
               info.e_sz, need);
        return false;
    }
    *e_sz = info.e_sz;
    *buf = g_malloc0(info.e_sz);
    return true;
}

static bool rp_queue_end(VivianReplay *rp, const char *name, uint8_t *buf,
                         uint32_t e_sz, uint32_t n)
{
    int r = vivian_lq_put(rp->s->lq, name, buf, e_sz, n, NULL);

    g_free(buf);
    if (r < 0) {
        VLOG_X(rp->s->log, VIVIAN_STREAM_LQ, "replay",
               "why=put name=%s err=%d", name, r);
        return false;
    }
    rp->elems += n;
    return true;
}

/* Newest head record at or before t (no interpolation), NULL when none. */
static const struct psl_replay_head *rp_head_at(VivianReplay *rp, int64_t t,
                                                uint64_t *n_out)
{
    uint64_t n = psl_replay_upto(&rp->rp, PSL_REPLAY_HEAD, t);

    if (n_out) {
        *n_out = n;
    }
    return n ? psl_replay_record(&rp->rp, PSL_REPLAY_HEAD, n - 1) : NULL;
}

/* One SlamDataQueue element from head record c (pv: the one before it). */
static bool rp_emit_head(VivianReplay *rp, const struct psl_replay_head *c,
                         const struct psl_replay_head *pv)
{
    struct psl_replay_raw cur, prev;
    uint32_t e_sz;
    uint8_t *el;

    if (!rp_queue_begin(rp, VIVIAN_LQ_SLAM_NAME, VIVIAN_LQ_SLAM_ESZ,
                        &el, &e_sz)) {
        return false;
    }
    psl_replay_to_raw(c->p, c->q, c->v, c->w, c->a, c->dw, &cur);
    psl_replay_to_raw(pv->p, pv->q, pv->v, pv->w, pv->a, pv->dw, &prev);
    rp_put64(el + 0x08, (uint64_t)rp_viv(rp, c->t));
    rp_algo_result(el + 0x20, &cur, rp_viv(rp, c->t), &prev,
                   rp_viv(rp, pv->t));
    el[0x20 + 0x41] = c->tracked ? 1 : 0;   /* confidence 0: tracking lost */
    return rp_queue_end(rp, VIVIAN_LQ_SLAM_NAME, el, e_sz, 1);
}

static void rp_write_head(VivianReplay *rp, int64_t t)
{
    const struct psl_replay_head *c, *pv;
    uint64_t n;

    c = rp_head_at(rp, t, &n);
    if (!c || n == rp->done[PSL_REPLAY_HEAD] ||
        !vivian_trk_algo_started(rp->s->trk, VIVIAN_TRK_ALGO_HEAD)) {
        return;
    }
    pv = n >= 2 ? psl_replay_record(&rp->rp, PSL_REPLAY_HEAD, n - 2) : c;
    if (rp_emit_head(rp, c, pv)) {
        if (!rp->done[PSL_REPLAY_HEAD]) {
            VLOG_S(rp->s->log, VIVIAN_STREAM_LQ, "replay",
                   "first-data q=%s sim_t=%" PRId64, VIVIAN_LQ_SLAM_NAME,
                   c->t);
        }
        rp->done[PSL_REPLAY_HEAD] = n;
    }
}

/* One ConDataQueue element and the two SimCtrlInput elements from record c. */
static bool rp_emit_controllers(VivianReplay *rp,
                                const struct psl_replay_controllers *c,
                                const struct psl_replay_controllers *pv)
{
    uint32_t e_sz, i_sz;
    uint8_t *el, *ic;
    int64_t viv;
    unsigned i;

    if (!rp_queue_begin(rp, "ConDataQueue", RP_ESZ_CON, &el, &e_sz)) {
        return false;
    }
    viv = rp_viv(rp, c->t);
    rp_put64(el, (uint64_t)viv);
    rp_put64(el + 8, (uint64_t)viv);
    for (i = 0; i < 2; i++) {
        const struct psl_replay_controller *pc;
        struct psl_replay_raw cur, prev;
        bool prev_tracked;

        if (!(c->ctrl[i].flags & PSL_REPLAY_CTRL_TRACKED)) {
            continue;               /* not tracked: the result stays all zero */
        }
        prev_tracked = (pv->ctrl[i].flags & PSL_REPLAY_CTRL_TRACKED) != 0;
        pc = prev_tracked ? &pv->ctrl[i] : &c->ctrl[i];
        psl_replay_to_raw(c->ctrl[i].p, c->ctrl[i].q, c->ctrl[i].v,
                          c->ctrl[i].w, NULL, NULL, &cur);
        psl_replay_to_raw(pc->p, pc->q, pc->v, pc->w, NULL, NULL, &prev);
        rp_algo_result(el + (i ? 0x190 : 0x20), &cur, viv, &prev,
                       prev_tracked ? rp_viv(rp, pv->t) : viv);
    }
    if (!rp_queue_end(rp, "ConDataQueue", el, e_sz, 1)) {
        return false;
    }
    /* the buttons: one SimCtrlInput element per hand (simulator-only queue) */
    if (rp_queue_begin(rp, "SimCtrlInput", RP_ESZ_SIMCTRL, &ic, &i_sz)) {
        g_free(ic);
        ic = g_malloc0((size_t)i_sz * 2);
        for (i = 0; i < 2; i++) {
            uint8_t *e = ic + (size_t)i_sz * i;

            rp_put64(e, (uint64_t)viv);
            rp_put32(e + 0x08, i);
            rp_put32(e + 0x0c, c->ctrl[i].buttons & 0x1ffu);
            rp_putf32(e + 0x10, (float)c->ctrl[i].trigger);
            rp_putf32(e + 0x14, (float)c->ctrl[i].squeeze);
            rp_putf32(e + 0x18, (float)c->ctrl[i].stick[0]);
            rp_putf32(e + 0x1c, (float)c->ctrl[i].stick[1]);
            rp_put32(e + 0x20, 100);        /* battery */
            rp_put32(e + 0x24,
                     (c->ctrl[i].flags & PSL_REPLAY_CTRL_CONNECTED) ? 0u : 1u);
        }
        rp_queue_end(rp, "SimCtrlInput", ic, i_sz, 2);
    }
    return true;
}

static void rp_write_controllers(VivianReplay *rp, int64_t t)
{
    const struct psl_replay_controllers *c, *pv;
    uint64_t n = psl_replay_upto(&rp->rp, PSL_REPLAY_CONTROLLERS, t);

    if (!n || n == rp->done[PSL_REPLAY_CONTROLLERS] ||
        !vivian_trk_algo_started(rp->s->trk, VIVIAN_TRK_ALGO_CTRL)) {
        return;
    }
    c = psl_replay_record(&rp->rp, PSL_REPLAY_CONTROLLERS, n - 1);
    pv = n >= 2 ? psl_replay_record(&rp->rp, PSL_REPLAY_CONTROLLERS, n - 2)
                : c;
    if (!rp_emit_controllers(rp, c, pv)) {
        return;
    }
    if (!rp->done[PSL_REPLAY_CONTROLLERS]) {
        VLOG_S(rp->s->log, VIVIAN_STREAM_LQ, "replay",
               "first-data q=ConDataQueue sim_t=%" PRId64, c->t);
    }
    rp->done[PSL_REPLAY_CONTROLLERS] = n;
}

static void rp_write_hands(VivianReplay *rp, int64_t t)
{
    const struct psl_replay_hands *c;
    const struct psl_replay_head *head;
    uint64_t n = psl_replay_upto(&rp->rp, PSL_REPLAY_HANDS, t);
    uint32_t e_sz;
    uint8_t *buf;
    int64_t viv;
    unsigned i, j;

    if (!n || n == rp->done[PSL_REPLAY_HANDS] ||
        !vivian_trk_algo_started(rp->s->trk, VIVIAN_TRK_ALGO_HAND) ||
        !vivian_trk_hand_dofae(rp->s->trk)) {
        return;
    }
    c = psl_replay_record(&rp->rp, PSL_REPLAY_HANDS, n - 1);
    /*
     * "the head record of the same simulation time" (backend-replay.md
     * section 2) = the newest head record at or before this one, as sim.c
     * resolves it; without one there is nothing to be relative to.
     */
    head = rp_head_at(rp, c->t, NULL);
    if (!head || !rp_queue_begin(rp, "HandDataQueue", RP_ESZ_HAND,
                                 &buf, &e_sz)) {
        return;
    }
    g_free(buf);
    buf = g_malloc0((size_t)e_sz * 2);
    viv = rp_viv(rp, c->t);
    for (i = 0; i < 2; i++) {
        const struct psl_replay_hand *hd = &c->hand[i];
        uint8_t *el = buf + (size_t)e_sz * i, *h = el + 0x20;

        rp_put64(el, (uint64_t)viv);
        rp_put64(el + 8, (uint64_t)viv);
        rp_put64(h + 0x4a0, (uint64_t)viv);
        rp_put64(h + 0x4a8, (uint64_t)viv);
        rp_put32(h + 0x4b4, i);                 /* type: 0 left, 1 right */
        if (!hd->tracked) {
            continue;                           /* flags cleared: not tracked */
        }
        h[0] = (uint8_t)(hd->pinch > 0.9 ? 3 : 1);  /* tracked | clicked */
        h[1] = 0;
        rp_rel_posef(h + 0x10, head, hd->wrist);
        for (j = 0; j < PSL_REPLAY_HAND_JOINTS; j++) {
            rp_rel_posef(h + 0x38 + 0x28 * j, head, hd->joints[j]);
        }
        rp_putf32(h + 0x458, (float)hd->pinch);     /* clickStrength */
        rp_rel_posef(h + 0x45c, head, hd->joints[0]);
        rp_putf32(h + 0x478, 1.0f);
        rp_put32(h + 0x47c, 1);                     /* HandConfidence */
        rp_rel_posef(h + 0xb30, head, hd->joints[0]);
        rp_rel_posef(h + 0xb84, head, hd->joints[0]);
    }
    if (rp_queue_end(rp, "HandDataQueue", buf, e_sz, 2)) {
        if (!rp->done[PSL_REPLAY_HANDS]) {
            VLOG_S(rp->s->log, VIVIAN_STREAM_LQ, "replay",
                   "first-data q=HandDataQueue sim_t=%" PRId64, c->t);
        }
        rp->done[PSL_REPLAY_HANDS] = n;
    }
}

static void rp_write_gaze(VivianReplay *rp, int64_t t)
{
    const struct psl_replay_gaze *c;
    uint64_t n = psl_replay_upto(&rp->rp, PSL_REPLAY_GAZE, t);
    uint32_t e_sz;
    uint8_t *el, *r;
    int64_t viv;

    if (!n || n == rp->done[PSL_REPLAY_GAZE] ||
        !vivian_trk_algo_started(rp->s->trk, VIVIAN_TRK_ALGO_EYE)) {
        return;
    }
    if (!rp_queue_begin(rp, "EyeDataQueue", RP_ESZ_EYE, &el, &e_sz)) {
        return;
    }
    c = psl_replay_record(&rp->rp, PSL_REPLAY_GAZE, n - 1);
    viv = rp_viv(rp, c->t);
    r = el + 0x20;
    rp_put64(el, (uint64_t)viv);
    rp_put64(el + 8, (uint64_t)viv);
    rp_put64(r, (uint64_t)viv);
    r[0x20d] = 1;                               /* eye position valid (0,0,0) */
    if (c->valid) {
        float wire[3];
        unsigned i;

        r[0x21c] = 1;
        psl_replay_gaze_wire(c, wire);          /* +z forward on the wire */
        for (i = 0; i < 3; i++) {
            rp_putf32(r + 0x220 + 4 * i, wire[i]);
        }
    }
    r[0x370] = 1;
    rp_putf32(r + 0x374, 63.0f);
    if (rp_queue_end(rp, "EyeDataQueue", el, e_sz, 1)) {
        if (!rp->done[PSL_REPLAY_GAZE]) {
            VLOG_S(rp->s->log, VIVIAN_STREAM_LQ, "replay",
                   "first-data q=EyeDataQueue sim_t=%" PRId64, c->t);
        }
        rp->done[PSL_REPLAY_GAZE] = n;
    }
}

/*
 * Every imu record up to t that has not been written yet - all of them, not
 * only the newest (backend-replay.md section 3) - as one accelerometer and
 * one gyroscope event, in that order, values as recorded.
 */
/*
 * One record is two sensor events (acc then gyro). The sensor service takes an
 * event only while that type is enabled and its queue is up, so events can be
 * refused - before the AP enables acc / gyro, or after it stops them. The
 * records are consumed either way (their time has passed, and on the device
 * nobody would be listening either), but the refusals are COUNTED and logged:
 * the AP comparing its IMU stream against the recording has to be able to see
 * that the model dropped samples rather than guess (hook "replay counts").
 */
static void rp_imu_event(VivianReplay *rp, unsigned type, uint64_t ts,
                         const float v[3])
{
    int r = vivian_sns_replay_event(rp->s->sns, type, ts, v, rp->temperature);

    if (r > 0) {
        rp->imu_sent++;
        return;
    }
    rp->imu_dropped++;
    if (rp->imu_dropped == 1 || rp->imu_dropped % 1000 == 0) {
        VLOG_X(rp->s->log, VIVIAN_STREAM_LQ, "replay",
               "why=imu-not-taken type=0x%x rc=%d dropped=%" PRIu64
               " ts=%" PRIu64, type, r, rp->imu_dropped, ts);
    }
}

static void rp_write_imu(VivianReplay *rp, int64_t t)
{
    uint64_t n = psl_replay_upto(&rp->rp, PSL_REPLAY_IMU, t), i;

    for (i = rp->done[PSL_REPLAY_IMU]; i < n; i++) {
        const struct psl_replay_imu *m =
            psl_replay_record(&rp->rp, PSL_REPLAY_IMU, i);
        float acc[3], gyro[3];
        unsigned k;

        for (k = 0; k < 3; k++) {
            acc[k] = (float)m->acc[k];
            gyro[k] = (float)m->gyro[k];
        }
        rp_imu_event(rp, 1, (uint64_t)rp_viv(rp, m->t), acc);
        rp_imu_event(rp, 2, (uint64_t)rp_viv(rp, m->t), gyro);
    }
    rp->done[PSL_REPLAY_IMU] = n;
}

/* Scheduled events whose time has come. */
static void rp_scenario(VivianReplay *rp, int64_t t)
{
    uint64_t n = psl_replay_upto(&rp->rp, PSL_REPLAY_SCENARIO, t), i;

    for (i = rp->done[PSL_REPLAY_SCENARIO]; i < n; i++) {
        const struct psl_replay_scenario *e =
            psl_replay_record(&rp->rp, PSL_REPLAY_SCENARIO, i);

        switch (e->code) {
        case PSL_REPLAY_EV_THERMAL:
            rp->temperature = (float)e->value[0];
            break;
        case PSL_REPLAY_EV_THROTTLE:
            rp->throttle = e->value[0] >= 1.0 ? (uint64_t)e->value[0] : 1;
            break;
        case PSL_REPLAY_EV_IPD:
            rp->ipd_um = (uint32_t)(e->value[0] * 1000.0 + 0.5);
            break;
        case PSL_REPLAY_EV_SLEEP:
            rp->asleep = true;
            break;
        case PSL_REPLAY_EV_WAKE:
            rp->asleep = false;
            break;
        default:
            break;
        }
        VLOG_S(rp->s->log, VIVIAN_STREAM_LQ, "replay",
               "scenario t=%" PRId64 " code=%u value=%.9g frame=%" PRIu64,
               e->t, e->code, e->value[0], rp->frame);
    }
    rp->done[PSL_REPLAY_SCENARIO] = n;
}

/* Everything that exists at simulation time t, in the order of section 3. */
static void rp_publish(VivianReplay *rp, int64_t t)
{
    rp_scenario(rp, t);
    rp_write_imu(rp, t);
    if (rp_frame_mode(rp)) {
        if (rp->pub_frame && rp->frame - rp->pub_frame < rp->throttle) {
            return;
        }
        rp->pub_frame = rp->frame;
    } else {
        if (rp->pub_time >= 0 &&
            t - rp->pub_time < (int64_t)(rp->throttle *
                                         rp->rp.frame_interval_ns)) {
            return;
        }
        rp->pub_time = t;
    }
    rp_write_head(rp, t);               /* first: hands are relative to it */
    rp_write_controllers(rp, t);
    rp_write_hands(rp, t);
    rp_write_gaze(rp, t);
}

/* Realtime packs: the model's own tick, one frame interval apart. */
static void rp_tick(void *opaque)
{
    VivianReplay *rp = opaque;
    int64_t now;

    if (!rp->loaded || rp_frame_mode(rp) || !rp->epoch) {
        return;
    }
    now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    if (now - rp->epoch <= (int64_t)rp->rp.duration_ns) {
        rp_publish(rp, now - rp->epoch);
        timer_mod(rp->tick, now + (int64_t)rp->rp.frame_interval_ns);
    }
}

/* ------------------------------------------------------------ live input */

static double rp_ld_f64(const uint8_t *p)
{
    uint64_t v = ldq_le_p(p);
    double d;

    memcpy(&d, &v, sizeof(d));
    return d;
}

static float rp_ld_f32(const uint8_t *p)
{
    uint32_t v = ldl_le_p(p);
    float f;

    memcpy(&f, &v, sizeof(f));
    return f;
}

/* One complete struct sim_live: becomes the newest head and controller records. */
static void rp_live_record(VivianReplay *rp, const uint8_t *m)
{
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    uint32_t flags = ldl_le_p(m + 12);
    struct psl_replay_controller *r, *l;
    unsigned i;

    rp->lhead_prev = rp->lhead;
    rp->lctrl_prev = rp->lctrl;
    memset(&rp->lhead, 0, sizeof(rp->lhead));
    memset(&rp->lctrl, 0, sizeof(rp->lctrl));
    rp->lhead.t = now;
    rp->lctrl.t = now;
    rp->lseq = ldl_le_p(m + 8);
    if (flags & RP_LIVE_HEAD) {
        for (i = 0; i < 3; i++) {
            rp->lhead.p[i] = rp_ld_f64(m + 16 + 8 * i);
        }
        for (i = 0; i < 4; i++) {
            rp->lhead.q[i] = rp_ld_f64(m + 40 + 8 * i);  /* x y z w, as the records */
        }
        rp->lhead.tracked = 1;
    } else {
        rp->lhead.q[3] = 1.0;
        rp->lhead.p[1] = 1.6;
    }
    /* velocities stay zero: the bridge sends poses only (same as copro-sim) */
    r = &rp->lctrl.ctrl[1];
    r->flags = PSL_REPLAY_CTRL_CONNECTED;
    r->q[3] = 1.0;
    if (flags & RP_LIVE_RCTL) {
        r->flags |= PSL_REPLAY_CTRL_TRACKED;
        for (i = 0; i < 3; i++) {
            r->p[i] = rp_ld_f64(m + 72 + 8 * i);
        }
        for (i = 0; i < 4; i++) {
            r->q[i] = rp_ld_f64(m + 96 + 8 * i);
        }
    }
    r->trigger = rp_ld_f32(m + 128);
    r->squeeze = rp_ld_f32(m + 132);
    r->stick[0] = rp_ld_f32(m + 136);
    r->stick[1] = rp_ld_f32(m + 140);
    r->buttons = ldl_le_p(m + 144);
    /* left controller: connected and parked where copro-sim's live mode parks it */
    l = &rp->lctrl.ctrl[0];
    l->flags = PSL_REPLAY_CTRL_CONNECTED | PSL_REPLAY_CTRL_TRACKED;
    l->p[0] = -0.25;
    l->p[1] = 0.90;
    l->p[2] = -0.20;
    l->q[3] = 1.0;
    if (!rp->lhave) {
        rp->lhead_prev = rp->lhead;
        rp->lctrl_prev = rp->lctrl;
        VLOG_S(rp->s->log, VIVIAN_STREAM_LQ, "replay", "live first seq=%u flags=0x%x",
               rp->lseq, flags);
    }
    rp->lhave = true;
    rp->lrecv = now;
    rp->lmsgs++;
}

static int rp_live_can_read(void *opaque)
{
    VivianReplay *rp = opaque;

    return (int)(RP_LIVE_SIZE - rp->lfill);
}

static void rp_live_read(void *opaque, const uint8_t *buf, int size)
{
    VivianReplay *rp = opaque;

    while (size > 0) {
        size_t n = MIN((size_t)size, RP_LIVE_SIZE - rp->lfill);

        memcpy(rp->lbuf + rp->lfill, buf, n);
        rp->lfill += n;
        buf += n;
        size -= (int)n;
        /* resynchronise on the magic: a byte stream can start mid-record */
        while (rp->lfill >= 4 && ldl_le_p(rp->lbuf) != RP_LIVE_MAGIC) {
            memmove(rp->lbuf, rp->lbuf + 1, --rp->lfill);
            if (rp->lbad++ == 0) {
                VLOG_X(rp->s->log, VIVIAN_STREAM_LQ, "replay", "why=live-resync");
            }
        }
        if (rp->lfill == RP_LIVE_SIZE) {
            if (ldl_le_p(rp->lbuf + 4) == RP_LIVE_VERSION) {
                rp_live_record(rp, rp->lbuf);
            } else {
                rp->lbad++;
            }
            rp->lfill = 0;
        }
    }
}

/* Publish the newest live records at the SLAM rate (slam-rate-hz), on the virtual clock. */
static void rp_live_tick(void *opaque)
{
    VivianReplay *rp = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
    int64_t period = NANOSECONDS_PER_SECOND / MAX(1u, rp->s->cfg.slam_rate_hz);

    if (rp->lhave && !rp->asleep) {
        struct psl_replay_head h = rp->lhead, hp = rp->lhead_prev;
        struct psl_replay_controllers c = rp->lctrl, cp = rp->lctrl_prev;

        /* stamped now: the pose is the newest the bridge sent, held between records */
        hp.t = now - period;
        h.t = now;
        cp.t = now - period;
        c.t = now;
        if (vivian_trk_algo_started(rp->s->trk, VIVIAN_TRK_ALGO_HEAD)) {
            rp_emit_head(rp, &h, &hp);
        }
        if (vivian_trk_algo_started(rp->s->trk, VIVIAN_TRK_ALGO_CTRL)) {
            rp_emit_controllers(rp, &c, &cp);
        }
        rp->lticks++;
    }
    timer_mod(rp->ltick, now + period);
}

int vivian_replay_command(VivianReplay *rp, uint32_t cmd, uint32_t arg0,
                          uint32_t arg1, const uint8_t *payload, size_t n,
                          uint8_t *out)
{
    if (cmd == PSL_SIM_CMD_INFO) {
        struct psl_sim_info info;

        memset(&info, 0, sizeof(info));
        info.status = rp->loaded ? PSL_SIM_OK : PSL_SIM_NO_RECORDING;
        if (rp->loaded) {
            info.advance = rp->rp.advance;
            info.frame_interval_ns = rp->rp.frame_interval_ns;
            info.frames = rp->rp.frames;
            info.duration_ns = rp->rp.duration_ns;
            info.frame = rp->frame;
            info.sim_time_ns = rp->frame ?
                psl_replay_frame_time(&rp->rp, rp->frame) : 0;
            info.epoch_host_ns = rp->epoch;
            memcpy(info.inputs_sha256, rp->rp.inputs_sha256, 32);
        }
        memcpy(out, &info, sizeof(info));
        VLOG_S(rp->s->log, VIVIAN_STREAM_LQ, "replay",
               "info status=%u frame=%" PRIu64, info.status, info.frame);
        return (int)sizeof(info);
    }
    if (cmd == PSL_SIM_CMD_STEP) {
        struct psl_sim_step st;

        memset(&st, 0, sizeof(st));
        st.status = PSL_SIM_OK;
        if (!rp->loaded) {
            st.status = PSL_SIM_NO_RECORDING;
        } else if (!rp_frame_mode(rp)) {
            if (rp->epoch) {
                st.status = PSL_SIM_NOT_FRAME;
            } else {
                rp->epoch = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);
                st.vivian_ns = rp_viv(rp, 0);
                timer_mod(rp->tick,
                          rp->epoch + (int64_t)rp->rp.frame_interval_ns);
                VLOG_S(rp->s->log, VIVIAN_STREAM_LQ, "replay",
                       "started advance=realtime epoch=%" PRId64, rp->epoch);
            }
        } else {
            uint32_t k;

            for (k = 0; k < (arg0 ? arg0 : 1); k++) {
                if (rp->frame >= rp->rp.frames) {
                    st.status = PSL_SIM_END;
                    break;
                }
                rp->frame++;
                rp->steps++;
                rp_publish(rp, psl_replay_frame_time(&rp->rp, rp->frame));
            }
            st.frame = rp->frame;
            st.sim_time_ns = rp->frame ?
                psl_replay_frame_time(&rp->rp, rp->frame) : 0;
            st.vivian_ns = rp_viv(rp, st.sim_time_ns);
            st.ipd_um = rp->ipd_um;
        }
        memcpy(out, &st, sizeof(st));
        if (st.status != PSL_SIM_OK || rp->frame <= 3 ||
            rp->frame == rp->rp.frames) {
            VLOG_S(rp->s->log, VIVIAN_STREAM_LQ, "replay",
                   "step n=%u status=%u frame=%" PRIu64
                   " sim_t=%" PRId64, arg0, st.status, st.frame,
                   st.sim_time_ns);
        }
        return (int)sizeof(st);
    }
    if (cmd == PSL_SIM_CMD_OUTPUT && n >= sizeof(struct psl_sim_output)) {
        struct psl_sim_output o;

        memcpy(&o, payload, sizeof(o));
        rp->outputs++;
        VLOG_S(rp->s->log, VIVIAN_STREAM_LQ, "replay",
               "output kind=%u target=%u frame=%" PRIu64
               " values=%.9g %.9g %.9g %.9g", arg0, arg1, rp->frame,
               o.value[0], o.value[1], o.value[2], o.value[3]);
        return 0;
    }
    VLOG_X(rp->s->log, VIVIAN_STREAM_LQ, "replay",
           "why=unknown-command cmd=0x%x", cmd);
    return 0;
}

uint32_t vivian_replay_queue_esz(VivianReplay *rp, const char *name,
                                 uint32_t dflt)
{
    if (!rp || !(rp->loaded || rp->live)) {
        return dflt;            /* no recording: the geometry is unchanged */
    }
    if (g_str_equal(name, "ConDataQueue")) {
        return RP_ESZ_CON;
    }
    if (g_str_equal(name, "HandDataQueue")) {
        return RP_ESZ_HAND;
    }
    if (g_str_equal(name, "EyeDataQueue")) {
        return RP_ESZ_EYE;
    }
    return dflt;
}

bool vivian_replay_loaded(VivianReplay *rp)
{
    return rp && rp->loaded;
}

bool vivian_replay_active(VivianReplay *rp)
{
    return rp && (rp->loaded || rp->live);
}

static void rp_live_hook(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianReplay *rp = opaque;
    int64_t now = qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL);

    vivian_hook_reply(ctx, "ok live=%s msgs=%" PRIu64 " bad=%" PRIu64 " ticks=%" PRIu64
                      " seq=%u age_ms=%" PRId64 " head=%.3f,%.3f,%.3f trigger=%.2f",
                      rp->live ? "on" : "off", rp->lmsgs, rp->lbad, rp->lticks, rp->lseq,
                      rp->lhave ? (now - rp->lrecv) / 1000000 : -1,
                      rp->lhead.p[0], rp->lhead.p[1], rp->lhead.p[2],
                      rp->lctrl.ctrl[1].trigger);
}

static void rp_hook(void *opaque, VivianHookCtx *ctx, const char *args)
{
    VivianReplay *rp = opaque;
    g_autofree char *dup = g_strdup(args ? args : "");
    char *sp = strchr(dup, ' ');
    const char *rest = "";

    if (sp) {
        *sp = '\0';
        rest = sp + 1;
    }
    if (!dup[0] || g_str_equal(dup, "status")) {
        vivian_hook_reply(ctx, "ok loaded=%s advance=%s interval=%" PRIu64
                          " frames=%" PRIu64 " frame=%" PRIu64
                          " head=%" PRIu64 " imu=%" PRIu64 " gaze=%" PRIu64
                          " hands=%" PRIu64 " ctrl=%" PRIu64
                          " scenario=%" PRIu64 " elems=%" PRIu64
                          " steps=%" PRIu64 " outputs=%" PRIu64
                          " temp=%.3f throttle=%" PRIu64 " ipd_um=%u "
                          "asleep=%s",
                          rp->loaded ? "on" : "off",
                          !rp->loaded ? "none" :
                          (rp_frame_mode(rp) ? "frame" : "realtime"),
                          rp->loaded ? rp->rp.frame_interval_ns : 0,
                          rp->loaded ? rp->rp.frames : 0, rp->frame,
                          rp->done[PSL_REPLAY_HEAD], rp->done[PSL_REPLAY_IMU],
                          rp->done[PSL_REPLAY_GAZE],
                          rp->done[PSL_REPLAY_HANDS],
                          rp->done[PSL_REPLAY_CONTROLLERS],
                          rp->done[PSL_REPLAY_SCENARIO], rp->elems,
                          rp->steps, rp->outputs, (double)rp->temperature,
                          rp->throttle, rp->ipd_um,
                          rp->asleep ? "on" : "off");
    } else if (g_str_equal(dup, "step")) {
        uint8_t out[VIVIAN_REPLAY_MAX_REPLY];
        uint64_t n = rest[0] ? g_ascii_strtoull(rest, NULL, 0) : 1;
        struct psl_sim_step st;

        if (n < 1 || n > 100000) {
            vivian_hook_reply(ctx, "err arg");
            return;
        }
        vivian_replay_command(rp, PSL_SIM_CMD_STEP, (uint32_t)n, 0, NULL, 0,
                              out);
        memcpy(&st, out, sizeof(st));
        vivian_hook_reply(ctx, "ok status=%u frame=%" PRIu64
                          " sim_t=%" PRId64 " viv=%" PRId64 " ipd_um=%u",
                          st.status, st.frame, st.sim_time_ns, st.vivian_ns,
                          st.ipd_um);
    } else if (g_str_equal(dup, "counts")) {
        /* imu_sent / imu_dropped are sensor EVENTS (two per imu record) */
        vivian_hook_reply(ctx, "ok imu_sent=%" PRIu64 " imu_dropped=%" PRIu64
                          " head=%" PRIu64 " imu=%" PRIu64
                          " gaze=%" PRIu64 " hands=%" PRIu64
                          " ctrl=%" PRIu64,
                          rp->imu_sent, rp->imu_dropped,
                          rp->loaded ?
                          psl_replay_count(&rp->rp, PSL_REPLAY_HEAD) : 0,
                          rp->loaded ?
                          psl_replay_count(&rp->rp, PSL_REPLAY_IMU) : 0,
                          rp->loaded ?
                          psl_replay_count(&rp->rp, PSL_REPLAY_GAZE) : 0,
                          rp->loaded ?
                          psl_replay_count(&rp->rp, PSL_REPLAY_HANDS) : 0,
                          rp->loaded ?
                          psl_replay_count(&rp->rp,
                                           PSL_REPLAY_CONTROLLERS) : 0);
    } else {
        vivian_hook_reply(ctx, "err arg");
    }
}

VivianReplay *vivian_replay_new(VivianEPState *s)
{
    VivianReplay *rp = g_new0(VivianReplay, 1);

    rp->s = s;
    rp->temperature = 30.0f;        /* as copro-sim starts */
    rp->throttle = 1;
    rp->pub_time = -1;
    return rp;
}

bool vivian_replay_realize(VivianReplay *rp, Error **errp)
{
    const char *path = rp->s->cfg.sim_replay;
    char hex[65];
    unsigned i;
    int e;

    vivian_hooks_register(rp->s->hooks, "replay", rp_hook, rp,
                          "replay status|step [n]|counts: replay of a "
                          "simulator recording (docs/m4-replay.md)");
    vivian_hooks_register(rp->s->hooks, "live", rp_live_hook, rp,
                          "live: live head/controller input (sim-live chardev, M5.6)");
    if (qemu_chr_fe_backend_connected(&rp->s->cfg.sim_live)) {
        if (path && path[0]) {
            error_setg(errp, "vivian-ep: sim-live and sim-replay exclude each other");
            return false;
        }
        rp->live = true;
        rp->ltick = timer_new_ns(QEMU_CLOCK_VIRTUAL, rp_live_tick, rp);
        qemu_chr_fe_set_handlers(&rp->s->cfg.sim_live, rp_live_can_read, rp_live_read,
                                 NULL, NULL, rp, NULL, true);
        timer_mod(rp->ltick, qemu_clock_get_ns(QEMU_CLOCK_VIRTUAL) +
                  NANOSECONDS_PER_SECOND / MAX(1u, rp->s->cfg.slam_rate_hz));
        VLOG_S(rp->s->log, VIVIAN_STREAM_LQ, "replay", "live attached rate=%u",
               rp->s->cfg.slam_rate_hz);
        return true;
    }
    if (!path || !path[0]) {
        return true;                /* off by default */
    }
    e = psl_replay_open(&rp->rp, path);
    if (e < 0) {
        error_setg(errp, "vivian-ep: sim-replay=%s cannot be read as a "
                   "replay pack: %s", path, strerror(-e));
        return false;
    }
    rp->loaded = true;
    rp->tick = timer_new_ns(QEMU_CLOCK_VIRTUAL, rp_tick, rp);
    for (i = 0; i < 32; i++) {
        snprintf(hex + 2 * i, 3, "%02x", rp->rp.inputs_sha256[i]);
    }
    VLOG_S(rp->s->log, VIVIAN_STREAM_LQ, "replay",
           "loaded advance=%s interval=%" PRIu64 " frames=%" PRIu64
           " duration=%" PRIu64 " head=%" PRIu64 " imu=%" PRIu64
           " gaze=%" PRIu64 " hands=%" PRIu64 " ctrl=%" PRIu64
           " scenario=%" PRIu64 " inputs=%s",
           rp_frame_mode(rp) ? "frame" : "realtime",
           rp->rp.frame_interval_ns, rp->rp.frames, rp->rp.duration_ns,
           psl_replay_count(&rp->rp, PSL_REPLAY_HEAD),
           psl_replay_count(&rp->rp, PSL_REPLAY_IMU),
           psl_replay_count(&rp->rp, PSL_REPLAY_GAZE),
           psl_replay_count(&rp->rp, PSL_REPLAY_HANDS),
           psl_replay_count(&rp->rp, PSL_REPLAY_CONTROLLERS),
           psl_replay_count(&rp->rp, PSL_REPLAY_SCENARIO), hex);
    return true;
}

void vivian_replay_reset(VivianReplay *rp)
{
    unsigned i;

    /*
     * A device reset puts the replay back to the start: the AP side is about
     * to set its services up again, and one run is one comparison.
     */
    rp->frame = 0;
    rp->epoch = 0;
    rp->steps = rp->outputs = rp->elems = 0;
    rp->imu_sent = rp->imu_dropped = 0;
    for (i = 0; i < PSL_REPLAY_STREAM_MAX; i++) {
        rp->done[i] = 0;
    }
    rp->temperature = 30.0f;
    rp->throttle = 1;
    rp->ipd_um = 0;
    rp->asleep = false;
    rp->pub_frame = 0;
    rp->pub_time = -1;
    if (rp->tick) {
        timer_del(rp->tick);
    }
    /* live input keeps flowing across a device reset: the newest pose is still the pose */
}

void vivian_replay_free(VivianReplay *rp)
{
    if (!rp) {
        return;
    }
    if (rp->tick) {
        timer_free(rp->tick);
    }
    if (rp->ltick) {
        timer_free(rp->ltick);
    }
    if (rp->loaded) {
        psl_replay_close(&rp->rp);
    }
    g_free(rp);
}
