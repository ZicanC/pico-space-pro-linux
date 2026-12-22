"""World simulation: a scripted scenario -> the input streams of a recording.

Every channel is a chain of minimum-jerk segments, so position, velocity and acceleration of
the head (and with them the IMU samples) are analytic derivatives, not finite differences.
See simulator/docs/scenario-format.md for the scenario file.
"""
import bisect
import math

from . import FRAME_INTERVAL_NS, expect, interact, room as room_mod
from .mathx import (minjerk, q_axis_angle, q_yaw_pitch, qmul, qrot, qrot_inv, vadd, vcross, vlerp, vscale, vsub,
                    vunit, yaw_pitch_to)
from .recording import BUTTONS

GRAVITY = 9.80665
IMU_INTERVAL_NS = 1000000          # 1 kHz
EFFECTORS = interact.EFFECTORS
# Rest position of each effector relative to the head, in the body frame (yaw only):
# (to the side, below the head, in front).
REST = {"hand_left": (-0.18, 0.40, 0.30), "hand_right": (0.18, 0.40, 0.30),
        "ctrl_left": (-0.28, 0.55, 0.25), "ctrl_right": (0.28, 0.55, 0.25)}


class ScenarioError(ValueError):
    pass


class Channel:
    """Piecewise function of time (seconds) with n components and two analytic derivatives.

    A segment goes from value a to value b with zero acceleration at both ends. With zero end
    velocities it is the minimum-jerk blend; a track (a list of timed points) uses the same
    quintic with Catmull-Rom end velocities, so position, velocity and acceleration stay
    continuous across its knots."""

    def __init__(self, v0):
        self.v0 = [float(x) for x in v0]
        self.t0s = []
        self.segs = []          # (t0, t1, a, b, va, vb); va / vb None for a minimum-jerk segment

    def end_time(self):
        return self.segs[-1][1] if self.segs else 0.0

    def end_value(self):
        return list(self.segs[-1][3]) if self.segs else list(self.v0)

    def _add(self, t0, t1, a, b, va=None, vb=None):
        if t0 < self.end_time() - 1e-9:
            raise ScenarioError("two moves of the same channel overlap")
        if t1 < t0:
            raise ScenarioError("negative duration")
        self.t0s.append(t0)
        self.segs.append((t0, t1, a, b, va, vb))

    def move(self, t0, dur, target):
        self._add(t0, t0 + dur, self.end_value(), [float(x) for x in target])

    def track(self, points):
        """points: [(t, value), ...] with increasing t, starting where the channel is now.
        The value is reached exactly at every point; the channel is at rest at both ends."""
        if len(points) < 2:
            return
        ts = [float(p[0]) for p in points]
        vs = [[float(x) for x in p[1]] for p in points]
        if any(b <= a for a, b in zip(ts, ts[1:])):
            raise ScenarioError("track times must increase")
        n = len(self.v0)
        vel = [[0.0] * n]
        for i in range(1, len(ts) - 1):
            vel.append([(vs[i + 1][k] - vs[i - 1][k]) / (ts[i + 1] - ts[i - 1]) for k in range(n)])
        vel.append([0.0] * n)
        for i in range(len(ts) - 1):
            self._add(ts[i], ts[i + 1], vs[i], vs[i + 1], vel[i], vel[i + 1])

    def at(self, t):
        """(value, first derivative, second derivative) at time t."""
        n = len(self.v0)
        i = bisect.bisect_right(self.t0s, t) - 1
        if i < 0:
            return list(self.v0), [0.0] * n, [0.0] * n
        t0, t1, a, b, va, vb = self.segs[i]
        if t >= t1:
            return list(b), [0.0] * n, [0.0] * n
        dur = t1 - t0
        tau = (t - t0) / dur
        if va is None:
            s, ds, dds = minjerk(tau)
            return ([a[k] + (b[k] - a[k]) * s for k in range(n)],
                    [(b[k] - a[k]) * ds / dur for k in range(n)],
                    [(b[k] - a[k]) * dds / (dur * dur) for k in range(n)])
        val, d1, d2 = [], [], []
        t2, t3 = tau * tau, tau * tau * tau
        for k in range(n):
            d, p, q = b[k] - a[k], va[k] * dur, vb[k] * dur
            c3 = 10.0 * d - 6.0 * p - 4.0 * q
            c4 = -15.0 * d + 8.0 * p + 7.0 * q
            c5 = 6.0 * d - 3.0 * p - 3.0 * q
            val.append(a[k] + p * tau + c3 * t3 + c4 * t3 * tau + c5 * t3 * t2)
            d1.append((p + 3.0 * c3 * t2 + 4.0 * c4 * t3 + 5.0 * c5 * t3 * tau) / dur)
            d2.append((6.0 * c3 * tau + 12.0 * c4 * t2 + 20.0 * c5 * t3) / (dur * dur))
        return val, d1, d2


# ---------------------------------------------------------------- hand model

_THUMB = [(-0.022, -0.008, -0.022), (-0.045, -0.016, -0.052), (-0.058, -0.022, -0.082), (-0.064, -0.026, -0.106)]
_THUMB_W = (0.0, 0.35, 0.7, 1.0)
# lateral offset, segment lengths (proximal, intermediate, distal)
_FINGERS = [(-0.024, (0.042, 0.026, 0.022)), (-0.004, (0.046, 0.030, 0.024)),
            (0.016, (0.042, 0.028, 0.023)), (0.034, (0.032, 0.020, 0.020))]
_INDEX_W = (0.0, 0.2, 0.5, 0.8, 1.0)
_OPEN_CURL = 0.15          # radians per joint of a resting hand: the fingers are practically straight
_FIST_CURL = 1.35          # added to that in a fist


def _finger(x, lengths, curl):
    pts = [(x * 0.5, 0.0, -0.028), (x, -0.004, -0.092)]
    y, z, ang = -0.004, -0.092, 0.0
    for length in lengths:
        ang += curl
        y -= length * math.sin(ang)
        z -= length * math.cos(ang)
        pts.append((x, y, z))
    return pts


def _open_tips():
    return _THUMB[3], _finger(_FINGERS[0][0], _FINGERS[0][1], _OPEN_CURL)[4]


def pinch_point(side):
    """Grab point of a hand in its wrist frame: where thumb tip and index tip meet."""
    tt, it = _open_tips()
    s = 1.0 if side == "right" else -1.0
    return [s * (tt[0] + it[0]) / 2.0, (tt[1] + it[1]) / 2.0, (tt[2] + it[2]) / 2.0]


def hand_joints_local(side, pinch, straight=1.0):
    """26 joint positions in the wrist frame (-Z towards the fingers, +Y out of the back of the
    hand, thumb on the inner side), OpenXR joint order. pinch 0 = open, 1 = thumb and index
    tips touching. The other fingers curl a little with the pinch. straight 1 = a resting hand,
    0 = the four fingers curled into a fist; the index finger stretches again while it goes to
    the thumb, so a pinch ends at the same point whatever the other fingers do."""
    s = 1.0 if side == "right" else -1.0
    fist = _FIST_CURL * (1.0 - straight)
    tt, it = _open_tips()
    mid = [(tt[i] + it[i]) / 2.0 for i in range(3)]
    pts = [(0.0, 0.0, -0.05), (0.0, 0.0, 0.0)]
    for j, p in enumerate(_THUMB):
        w = _THUMB_W[j] * pinch
        pts.append(tuple(p[i] + w * (mid[i] - tt[i]) for i in range(3)))
    for f, (x, lengths) in enumerate(_FINGERS):
        if f == 0:
            index = _finger(x, lengths, _OPEN_CURL + fist * (1.0 - pinch))
            for j, p in enumerate(index):
                w = _INDEX_W[j] * pinch
                pts.append(tuple(p[i] + w * (mid[i] - index[4][i]) for i in range(3)))
        else:
            pts.extend(_finger(x, lengths, _OPEN_CURL + 0.35 * pinch + fist))
    return [[s * p[0], p[1], p[2]] for p in pts]


# ---------------------------------------------------------------- scenario

class World:
    def __init__(self, room, scenario):
        self.room = room
        self.scn = scenario
        start = scenario.get("start", {})
        pos = start.get("pos", [0.0, 0.6])
        height = float(start.get("height", 1.62))
        self.pos = Channel([pos[0], height, pos[1]])
        self.yaw = Channel([math.radians(start.get("yaw_deg", 0.0))])
        self.pitch = Channel([math.radians(start.get("pitch_deg", 0.0))])
        self.gaze_target = Channel([0.0, 0.0, 0.0])
        self.gaze_engage = Channel([0.0])
        self.eyes = Channel([0.0, 0.0])                      # yaw, pitch in the head, without a target
        self.target = {e: Channel([0.0, 0.0, 0.0]) for e in EFFECTORS}
        self.engage = {e: Channel([0.0]) for e in EFFECTORS}
        self.grip = {e: Channel([0.0]) for e in EFFECTORS}
        self.wrist = {e: Channel([0.0, 0.0, 0.0]) for e in EFFECTORS[:2]}   # yaw, pitch, roll
        self.straight = {e: Channel([1.0]) for e in EFFECTORS[:2]}
        self.trigger = {e: Channel([0.0]) for e in EFFECTORS[2:]}
        self.stick = {e: Channel([0.0, 0.0]) for e in EFFECTORS[2:]}
        self.buttons = {e: [] for e in EFFECTORS[2:]}       # (t0, t1, name)
        self.gaze_invalid = []                               # (t0, t1)
        self.untracked = {e: [] for e in EFFECTORS}          # (t0, t1)
        self.untracked["head"] = []
        self.disconnected = {e: [] for e in EFFECTORS[2:]}   # (t0, t1)
        self.scenario_events = []
        self.use_hands = bool(scenario.get("hands", True))
        self.use_controllers = bool(scenario.get("controllers", True))
        self.obj_pos = {o["id"]: list(o["pose"]["p"]) for o in room["objects"]}
        self.holding = {}
        end = self._run(scenario.get("steps", []), 0.0)
        # Timeline: steps with their own start time ("at", seconds), independent of each other.
        for step in sorted(scenario.get("timeline", []), key=lambda st: float(st.get("at", 0.0))):
            if not isinstance(step.get("at"), (int, float)) or step["at"] < 0:
                raise ScenarioError("a timeline step needs a start time \"at\" >= 0")
            end = max(end, self._step(step, float(step["at"])))
        self.end = end + float(scenario.get("tail", 0.3))

    # -- building the timeline

    def _point(self, step):
        if "object" in step:
            if step["object"] not in self.obj_pos:
                raise ScenarioError(f"unknown object {step['object']!r}")
            return list(self.obj_pos[step["object"]])
        if "point" in step:
            return [float(x) for x in step["point"]]
        raise ScenarioError(f"step {step.get('do')!r} needs object or point")

    def _effector(self, step):
        e = step.get("effector")
        if e not in EFFECTORS:
            raise ScenarioError(f"effector must be one of {EFFECTORS}")
        if (e.startswith("hand") and not self.use_hands) or (e.startswith("ctrl") and not self.use_controllers):
            raise ScenarioError(f"{e} is switched off in this scenario")
        return e

    def _hand(self, step):
        e = self._effector(step)
        if e not in self.wrist:
            raise ScenarioError(f"step {step['do']!r} is for hand_left and hand_right only")
        return e

    @staticmethod
    def _number(step, key, lo, hi, default=None):
        v = step.get(key, default)
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
            raise ScenarioError(f"step {step['do']!r}: {key} must be a number from {lo} to {hi}")
        return float(v)

    def _look_along(self, t, dur, yaw_pitch):
        """The eyes turn to a direction in the head and keep it while the head moves."""
        self.eyes.move(t, dur if self.gaze_engage.end_value()[0] == 0.0 else 0.0, yaw_pitch)
        self.gaze_engage.move(t, dur, [0.0])

    def _reach(self, e, t, dur, point):
        if self.engage[e].end_value()[0] == 0.0:
            self.target[e].move(t, 0.0, point)
            self.engage[e].move(t, dur, [1.0])
        else:
            self.target[e].move(t, dur, point)

    def _run(self, steps, t):
        for step in steps:
            t = self._step(step, t)
        return t

    def _step(self, step, t):
        do = step.get("do")
        dur = float(step.get("dur", 0.0))
        if do == "parallel":
            return max([self._run(branch, t) for branch in step["steps"]] + [t])
        if do == "wait":
            pass
        elif do == "walk":
            cur = self.pos.end_value()
            to = step["to"]
            self.pos.move(t, dur, [to[0], float(step.get("height", cur[1])), to[1]])
        elif do == "track":
            # Timed points for the head: [[t, x, z, yaw_deg, pitch_deg], ...], t relative to the step.
            pts = step.get("points", [])
            if len(pts) < 2 or any(len(p) != 5 for p in pts):
                raise ScenarioError("track needs at least two points of [t, x, z, yaw_deg, pitch_deg]")
            height = self.pos.end_value()[1]
            self.pos.track([(t + p[0], [p[1], height, p[2]]) for p in pts])
            self.yaw.track([(t + p[0], [math.radians(p[3])]) for p in pts])
            self.pitch.track([(t + p[0], [math.radians(p[4])]) for p in pts])
            return t + float(pts[-1][0])
        elif do == "turn":
            if "yaw_deg" in step:
                self.yaw.move(t, dur, [math.radians(step["yaw_deg"])])
            if "pitch_deg" in step:
                self.pitch.move(t, dur, [math.radians(step["pitch_deg"])])
        elif do == "face":
            yaw, pitch = yaw_pitch_to(vsub(self._point(step), self.pos.end_value()))
            cur = self.yaw.end_value()[0]
            yaw = cur + math.remainder(yaw - cur, 2.0 * math.pi)
            self.yaw.move(t, dur, [yaw])
            self.pitch.move(t, dur, [pitch * float(step.get("pitch_share", 0.6))])
        elif do == "look":
            if step.get("object") is None and step.get("point") is None:
                self._look_along(t, dur, [math.radians(self._number(step, k, -90, 90, 0.0))
                                          for k in ("yaw_deg", "pitch_deg")])
            elif "yaw_deg" in step or "pitch_deg" in step:
                raise ScenarioError("look needs a target or a direction, not both")
            elif self.gaze_engage.end_value()[0] == 0.0:
                self.gaze_target.move(t, 0.0, self._point(step))
                self.gaze_engage.move(t, dur, [1.0])
            else:
                self.gaze_target.move(t, dur, self._point(step))
        elif do == "reach":
            self._reach(self._effector(step), t, dur, self._point(step))
        elif do == "grip":
            self.grip[self._effector(step)].move(t, dur, [float(step["value"])])
        elif do == "open":
            self.straight[self._hand(step)].move(t, dur, [self._number(step, "value", 0, 1)])
        elif do == "wrist":
            e = self._hand(step)
            names = ("yaw_deg", "pitch_deg", "roll_deg")
            if not any(k in step for k in names):
                raise ScenarioError("wrist needs yaw_deg, pitch_deg or roll_deg")
            self.wrist[e].move(t, dur, [math.radians(self._number(step, k, -360, 360)) if k in step else now
                                        for k, now in zip(names, self.wrist[e].end_value())])
        elif do == "grab":
            e = self._effector(step)
            self._reach(e, t, dur * 0.7, self._point(step))
            self.grip[e].move(t + dur * 0.7, dur * 0.3, [1.0])
            self.holding[e] = step["object"]
        elif do == "carry":
            e = self._effector(step)
            to = [float(x) for x in step["to"]]
            self.target[e].move(t, dur, to)
            if e in self.holding:
                self.obj_pos[self.holding[e]] = to
        elif do == "release":
            e = self._effector(step)
            self.grip[e].move(t, dur * 0.4, [0.0])
            self.engage[e].move(t + dur * 0.4, dur * 0.6, [0.0])
            self.holding.pop(e, None)
        elif do == "press":
            e = self._effector(step)
            if not e.startswith("ctrl") or step.get("button") not in BUTTONS:
                raise ScenarioError("press needs a controller and a button name")
            self.buttons[e].append((t, t + dur, step["button"]))
        elif do == "trigger":
            e = self._effector(step)
            self.trigger[e].move(t, dur, [float(step["value"])])
        elif do == "stick":
            e = self._effector(step)
            self.stick[e].move(t, dur, [float(step["x"]), float(step["y"])])
        elif do == "blink":
            self.gaze_invalid.append((t, t + dur))
        elif do == "lose":
            who = "head" if step.get("effector") == "head" else self._effector(step)
            self.untracked[who].append((t, t + dur))
        elif do == "disconnect":
            e = self._effector(step)
            if not e.startswith("ctrl"):
                raise ScenarioError("only controllers can be disconnected")
            self.disconnected[e].append((t, t + dur))
        elif do == "sleep":
            # Asleep nothing is tracked; after waking tracking needs a moment to come back.
            back = t + dur + float(step.get("reloc", 0.4))
            for who in self.untracked:
                self.untracked[who].append((t, back))
            self.gaze_invalid.append((t, back))
            self.scenario_events.append((t, {"type": "sleep"}))
            self.scenario_events.append((t + dur, {"type": "wake"}))
            return back
        elif do in ("thermal", "throttle", "ipd"):
            self.scenario_events.append((t, {"type": do, "value": float(step["value"])}))
        elif do == "event":
            rec = {k: v for k, v in step.items() if k not in ("do", "dur")}
            if not isinstance(rec.get("type"), str):
                raise ScenarioError("event needs a type")
            self.scenario_events.append((t, rec))
        else:
            raise ScenarioError(f"unknown step {do!r}")
        return t + dur

    # -- sampling

    def head(self, t):
        p, v, a = self.pos.at(t)
        (yaw,), (dyaw,), (ddyaw,) = self.yaw.at(t)
        (pitch,), (dpitch,), (ddpitch,) = self.pitch.at(t)
        q = q_yaw_pitch(yaw, pitch)
        qy = q_axis_angle([0.0, 1.0, 0.0], yaw)
        x_axis = qrot(qy, [1.0, 0.0, 0.0])
        w = vadd([0.0, dyaw, 0.0], vscale(x_axis, dpitch))
        # d/dt of the rotated pitch axis: yaw rate x axis
        dw = vadd(vadd([0.0, ddyaw, 0.0], vscale(x_axis, ddpitch)),
                  vscale(vcross([0.0, dyaw, 0.0], x_axis), dpitch))
        out = {"p": p, "q": q, "v": v, "w": w, "a": a, "dw": dw}
        if not self._tracked("head", t):
            out["tracked"] = False
        return out, (yaw, dyaw)

    def imu(self, t):
        h, _ = self.head(t)
        acc = qrot_inv(h["q"], vadd(h["a"], [0.0, GRAVITY, 0.0]))
        return {"acc": acc, "gyro": qrot_inv(h["q"], h["w"])}

    def gaze(self, t, head):
        (s,), _, _ = self.gaze_engage.at(t)
        (yaw, pitch), _, _ = self.eyes.at(t)
        ahead = [0.0, 0.0, -2.0]
        if yaw or pitch:
            ahead = qrot(q_yaw_pitch(yaw, pitch), ahead)
        fwd = vadd(head["p"], qrot(head["q"], ahead))
        tgt, _, _ = self.gaze_target.at(t)
        d = vunit(vsub(vlerp(fwd, tgt, s), head["p"]))
        valid = not any(a <= t < b for a, b in self.gaze_invalid)
        return {"dir": qrot_inv(head["q"], d), "valid": valid}

    def effector(self, e, t, head, yaw, dyaw):
        """Grab point, orientation, linear and angular velocity of an effector (room frame)."""
        side, down, fwd = REST[e]
        qb = q_axis_angle([0.0, 1.0, 0.0], yaw)
        off = qrot(qb, [side, -down, -fwd])
        rest = vadd(head["p"], off)
        drest = vadd(head["v"], vcross([0.0, dyaw, 0.0], off))
        (s,), (ds,), _ = self.engage[e].at(t)
        tgt, dtgt, _ = self.target[e].at(t)
        p = vlerp(rest, tgt, s)
        v = vadd(vadd(drest, vscale(vsub(tgt, rest), ds)), vscale(vsub(dtgt, drest), s))
        return p, qb, v, [0.0, dyaw, 0.0]

    def _tracked(self, e, t):
        return not any(a <= t < b for a, b in self.untracked[e])

    def hand(self, side, t, head, yaw, dyaw):
        e = "hand_" + side
        if not self.use_hands or not self._tracked(e, t):
            return {"tracked": False}
        grab, q, _, _ = self.effector(e, t, head, yaw, dyaw)
        (wyaw, wpitch, wroll), _, _ = self.wrist[e].at(t)
        if wyaw or wpitch or wroll:
            q = qmul(q, qmul(q_yaw_pitch(wyaw, wpitch), q_axis_angle([0.0, 0.0, 1.0], wroll)))
        wrist = vsub(grab, qrot(q, pinch_point(side)))
        (pinch,), _, _ = self.grip[e].at(t)
        pinch = min(1.0, max(0.0, pinch))
        (straight,), _, _ = self.straight[e].at(t)
        joints = [vadd(wrist, qrot(q, j)) + list(q) for j in hand_joints_local(side, pinch, straight)]
        return {"tracked": True, "wrist": {"p": wrist, "q": list(q)}, "joints": joints, "pinch": pinch}

    def controller(self, side, t, head, yaw, dyaw):
        e = "ctrl_" + side
        (trigger,), _, _ = self.trigger[e].at(t)
        (squeeze,), _, _ = self.grip[e].at(t)
        stick, _, _ = self.stick[e].at(t)
        down = {n for a, z, n in self.buttons[e] if a <= t < z}
        # A pressed button is also touched; so is a trigger that is pulled at all.
        down |= {b + "_touch" for b in down if b + "_touch" in BUTTONS}
        trigger = min(1.0, max(0.0, trigger))
        if trigger > 0.0:
            down.add("trigger_touch")
        out = {"tracked": self.use_controllers and self._tracked(e, t),
               "buttons": [b for b in BUTTONS if b in down],
               "trigger": trigger, "squeeze": min(1.0, max(0.0, squeeze)),
               "stick": [min(1.0, max(-1.0, x)) for x in stick]}
        if any(a <= t < b for a, b in self.disconnected[e]):
            # A controller that is off reports nothing: no pose, no buttons, no axes.
            return {"tracked": False, "connected": False, "buttons": [], "trigger": 0.0, "squeeze": 0.0,
                    "stick": [0.0, 0.0]}
        if out["tracked"]:
            p, q, v, w = self.effector(e, t, head, yaw, dyaw)
            out.update({"p": p, "q": list(q), "v": v, "w": w})
        return out

    def streams(self, frame_interval_ns):
        """All input streams plus the events the room application is expected to report."""
        end_ns = int(round(self.end * 1e9))
        frames = end_ns // frame_interval_ns + 1
        duration = (frames - 1) * frame_interval_ns
        out = {"head": [], "imu": [], "gaze": [], "hands": [], "controllers": []}
        for k in range(frames):
            t_ns = k * frame_interval_ns
            t = t_ns * 1e-9
            head, (yaw, dyaw) = self.head(t)
            gaze = self.gaze(t, head)
            hands = {s: self.hand(s, t, head, yaw, dyaw) for s in ("left", "right")}
            ctrls = {s: self.controller(s, t, head, yaw, dyaw) for s in ("left", "right")}
            out["head"].append({"t": t_ns, **head})
            out["gaze"].append({"t": t_ns, **gaze})
            out["hands"].append({"t": t_ns, **hands})
            out["controllers"].append({"t": t_ns, **ctrls})
        t_ns = 0
        while t_ns <= duration:
            out["imu"].append({"t": t_ns, **self.imu(t_ns * 1e-9)})
            t_ns += IMU_INTERVAL_NS
        scenario = [{"t": min(duration, int(round(t * 1e9))), **rec}
                    for t, rec in sorted(self.scenario_events, key=lambda x: x[0])]
        if scenario:
            out["scenario"] = scenario
        states = expect.frame_states(frames, frame_interval_ns, scenario)
        soft = expect.ipd_rounded_m(float(self.scn.get("soft_ipd_mm", 63.0)))
        out["expect_events"] = interact.expected_events(self.room, expect.observations(out, states), soft)
        return out, frames, duration


def generate(room_path, scenario, directory, *, rate_hz=None, advance="frame"):
    """Write the recording of a scenario into directory. Returns the manifest."""
    from . import recording
    room = room_mod.load(room_path)
    rate = int(rate_hz or scenario.get("rate_hz", 72))
    if rate not in FRAME_INTERVAL_NS:
        raise ScenarioError(f"rate_hz must be one of {sorted(FRAME_INTERVAL_NS)}")
    interval = FRAME_INTERVAL_NS[rate]
    streams, frames, duration = World(room, scenario).streams(interval)
    return recording.write(directory, room_path, streams, name=scenario.get("name", ""), advance=advance,
                           frame_interval_ns=interval, frames=frames, duration_ns=duration,
                           extra={"scenario": scenario})
