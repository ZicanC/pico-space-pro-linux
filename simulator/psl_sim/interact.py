"""Reference interaction rules: what the room application decides from one frame of poses.

The room application (simulator/app/psl-room-app.c) implements the same rules on the poses it
gets from OpenXR. This module applies them to the true input streams, which gives the events
a recording is expected to produce. See simulator/docs/room-app.md.
"""
from .mathx import pose_inv, pose_mul, q_axis_angle, qrot, qrot_inv, vadd, vnorm, vscale, vsub

EFFECTORS = ("hand_left", "hand_right", "ctrl_left", "ctrl_right")
DEVICES = ("head", "gaze") + EFFECTORS      # order of tracking_lost / tracking_found events
PINCH_CLOSE_M = 0.025      # thumb tip to index tip: closes below, opens above PINCH_OPEN_M
PINCH_OPEN_M = 0.045
SQUEEZE_CLOSE = 0.7        # controller squeeze: closes at or above, opens below SQUEEZE_OPEN
SQUEEZE_OPEN = 0.3
GRAB_MARGIN_M = 0.03       # the grab point may be this far outside the object's box
GAZE_RANGE_M = 10.0
THUMB_TIP, INDEX_TIP, WRIST = 5, 10, 1


def ray_box(origin, direction, center, half, q):
    """Distance along a ray to an oriented box, or None. The origin inside the box counts as 0."""
    o = qrot_inv(q, vsub(origin, center))
    d = qrot_inv(q, direction)
    tmin, tmax = 0.0, GAZE_RANGE_M
    for i in range(3):
        if abs(d[i]) < 1e-12:
            if abs(o[i]) > half[i]:
                return None
            continue
        t1 = (-half[i] - o[i]) / d[i]
        t2 = (half[i] - o[i]) / d[i]
        if t1 > t2:
            t1, t2 = t2, t1
        if t1 > tmin:
            tmin = t1
        if t2 < tmax:
            tmax = t2
        if tmin > tmax:
            return None
    return tmin


def hand_effector(hand):
    """Effector of a hand record (room frame): grab point between thumb tip and index tip."""
    if not hand or not hand["tracked"]:
        return None
    tt, it = hand["joints"][THUMB_TIP][:3], hand["joints"][INDEX_TIP][:3]
    return {"p": vscale(vadd(tt, it), 0.5), "q": hand["joints"][WRIST][3:], "grip": vnorm(vsub(tt, it))}


def ctrl_effector(ctrl):
    if not ctrl or not ctrl["tracked"]:
        return None
    return {"p": ctrl["p"], "q": ctrl["q"], "grip": ctrl["squeeze"]}


class Interaction:
    def __init__(self, room):
        self.objects = []
        for o in room["objects"]:
            self.objects.append({"id": o["id"], "p": list(o["pose"]["p"]), "q": list(o["pose"]["q"]),
                                 "half": [s / 2.0 for s in o["size"]], "grabbable": o["grabbable"],
                                 "held_by": None})
        self.furniture = [(f["center"], [s / 2.0 for s in f["size"]], q_axis_angle([0.0, 1.0, 0.0], f["yaw"]))
                          for f in room["furniture"]]
        self.eff = {name: {"closed": False, "held": None, "rel": None} for name in EFFECTORS}
        self.gaze_object = None
        self.valid = {name: None for name in DEVICES}       # None: not seen yet
        self.ipd = None

    def _closed(self, name, state, grip):
        if name.startswith("hand"):
            if not state["closed"] and grip < PINCH_CLOSE_M:
                return True
            if state["closed"] and grip > PINCH_OPEN_M:
                return False
        else:
            if not state["closed"] and grip >= SQUEEZE_CLOSE:
                return True
            if state["closed"] and grip < SQUEEZE_OPEN:
                return False
        return state["closed"]

    def step(self, t, frame, gaze, effectors, head_valid=True, ipd=None):
        """gaze: (origin, direction) in the room frame or None. effectors: {name: effector or None}.
        ipd: interpupillary distance in metres rounded to 0.1 mm, or None when unknown.
        Returns the events of this frame."""
        events = []
        now = {"head": head_valid, "gaze": gaze is not None}
        now.update({name: effectors.get(name) is not None for name in EFFECTORS})
        for name in DEVICES:
            if self.valid[name] is not None and self.valid[name] != now[name]:
                events.append({"t": t, "frame": frame, "type": "tracking_found" if now[name] else "tracking_lost",
                               "object": name})
            self.valid[name] = now[name]
        for name in EFFECTORS:
            e = effectors.get(name)
            st = self.eff[name]
            closed = self._closed(name, st, e["grip"]) if e else False
            if st["held"] is not None and e:
                st["held"]["p"], st["held"]["q"] = pose_mul((e["p"], e["q"]), st["rel"])
            if closed and not st["closed"] and st["held"] is None:
                best = None
                for o in self.objects:
                    if not o["grabbable"] or o["held_by"] is not None:
                        continue
                    local = qrot_inv(o["q"], vsub(e["p"], o["p"]))
                    if all(abs(local[i]) <= o["half"][i] + GRAB_MARGIN_M for i in range(3)):
                        dist = vnorm(local)
                        if best is None or dist < best[0]:
                            best = (dist, o)
                if best:
                    o = best[1]
                    o["held_by"] = name
                    st["held"] = o
                    st["rel"] = pose_mul(pose_inv((e["p"], e["q"])), (o["p"], o["q"]))
                    events.append({"t": t, "frame": frame, "type": "grab", "object": o["id"], "by": name})
                    if name.startswith("ctrl"):
                        events.append({"t": t, "frame": frame, "type": "haptic", "by": name})
            elif not closed and st["held"] is not None:
                o = st["held"]
                o["held_by"] = None
                st["held"] = None
                st["rel"] = None
                events.append({"t": t, "frame": frame, "type": "release", "object": o["id"], "by": name,
                               "p": list(o["p"]), "q": list(o["q"])})
            st["closed"] = closed

        hit = None
        if gaze:
            origin, direction = gaze
            best_t = None
            for o in self.objects:
                d = ray_box(origin, direction, o["p"], o["half"], o["q"])
                if d is not None and (best_t is None or d < best_t):
                    best_t, hit = d, o["id"]
            if hit is not None:
                for center, half, q in self.furniture:
                    d = ray_box(origin, direction, center, half, q)
                    if d is not None and d < best_t - 1e-9:
                        hit = None
                        break
        if hit != self.gaze_object:
            if self.gaze_object is not None:
                events.append({"t": t, "frame": frame, "type": "gaze_leave", "object": self.gaze_object})
            if hit is not None:
                events.append({"t": t, "frame": frame, "type": "gaze_enter", "object": hit})
            self.gaze_object = hit
        if ipd is not None:
            if self.ipd is not None and ipd != self.ipd:
                events.append({"t": t, "frame": frame, "type": "ipd_change", "value": ipd})
            self.ipd = ipd
        return events


def expected_events(room, observed, soft_ipd_m=None, tracks=None):
    """observed: iterable of (state, head, gaze, hands, controllers) from expect.observations().
    tracks: a list that receives, per frame, the scene after the frame:
    {"poses": {object id: (position, orientation)}, "gaze": object id or None, "held": [object ids]}."""
    from .expect import gaze_ray, ipd_rounded_m
    it = Interaction(room)
    out = []
    for st, head, gaze, hands, ctrls in observed:
        eff = {"hand_left": hand_effector(hands["left"]), "hand_right": hand_effector(hands["right"]),
               "ctrl_left": ctrl_effector(ctrls["left"]), "ctrl_right": ctrl_effector(ctrls["right"])}
        ipd = ipd_rounded_m(st.ipd_mm) if st.ipd_mm is not None else soft_ipd_m
        out.extend(it.step(st.t, st.frame, gaze_ray(head, gaze), eff, head.get("tracked", True), ipd))
        if tracks is not None:
            tracks.append({"poses": {o["id"]: (list(o["p"]), list(o["q"])) for o in it.objects},
                           "gaze": it.gaze_object, "held": [o["id"] for o in it.objects if o["held_by"]]})
    return out
