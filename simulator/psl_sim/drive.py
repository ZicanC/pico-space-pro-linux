"""Keyboard / mouse input -> a scenario.

An input log is a list of timestamped events (JSON Lines, see simulator/docs/drive.md):
    {"t": 1250, "key": "w", "down": true}     t in milliseconds since the start
    {"t": 1300, "mouse": [12, -3]}            pointer movement in pixels (x right, y down)
    {"t": 9000, "end": true}
`to_scenario()` runs a fixed-step model of a person over it and returns a scenario
(psl_sim.world) whose head motion is a track through the model's positions and whose
actions (look, grab, carry, release) are timeline steps. The live tool tools/psl-drive
writes such a log; scripted logs go through exactly the same code.
"""
import json
import math

from .mathx import q_yaw_pitch, qrot, vadd, vdot, vnorm, vscale, vsub

TICK_MS = 50                # model step and spacing of the head track points
TICK_S = TICK_MS / 1000.0
WALK_SPEED = 1.0            # m/s
TURN_RATE = math.radians(90.0)      # rad/s with the arrow keys
MOUSE_RAD_PER_PX = math.radians(0.15)
PITCH_LIMIT = math.radians(70.0)
WALL_MARGIN = 0.35          # the head stays this far from the walls
REACH_M = 1.3               # how far an object may be to be grabbed
CARRY_AHEAD_M = 0.45        # a carried object goes this far in front of the head ...
CARRY_BELOW_M = 0.45        # ... and this far below it

KEYS = {
    "w": "forward", "s": "back", "a": "left", "d": "right",
    "Left": "turn_left", "Right": "turn_right", "Up": "look_up", "Down": "look_down",
    "l": "look", "k": "look_ahead",
    "g": "grab_hand", "c": "carry_hand", "r": "release_hand",
    "h": "grab_ctrl", "v": "carry_ctrl", "j": "release_ctrl",
    "b": "button", "t": "trigger",
}
HELP = ("W A S D walk   arrows / mouse turn   L look at the nearest object   K look ahead\n"
        "G grab with the right hand   C carry in front   R release\n"
        "H grab with the left controller   V carry   J release   B press A/X   T pull the trigger\n"
        "Enter or Escape: finish")


class DriveError(ValueError):
    pass


def load_log(path):
    out = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError as e:
                raise DriveError(f"{path}:{n}: {e}") from None
            check_event(ev, f"{path}:{n}")
            out.append(ev)
    return out


def check_event(ev, where="event"):
    if not isinstance(ev, dict) or not isinstance(ev.get("t"), (int, float)) or ev["t"] < 0:
        raise DriveError(f"{where}: needs a time t >= 0 (milliseconds)")
    if "key" in ev:
        if ev["key"] not in KEYS or not isinstance(ev.get("down"), bool):
            raise DriveError(f"{where}: key must be one of {sorted(KEYS)} with down true / false")
    elif "mouse" in ev:
        m = ev["mouse"]
        if not (isinstance(m, list) and len(m) == 2 and all(isinstance(x, (int, float)) for x in m)):
            raise DriveError(f"{where}: mouse needs [dx, dy]")
    elif ev.get("end") is not True:
        raise DriveError(f"{where}: needs key, mouse or end")


class DriveModel:
    """The person: where the head is and which way it faces, stepped at TICK_S."""

    def __init__(self, room, start=None):
        start = start or {}
        pos = start.get("pos", [0.0, 0.6])
        self.room = room
        self.x, self.z = float(pos[0]), float(pos[1])
        self.height = float(start.get("height", 1.62))
        self.yaw = math.radians(start.get("yaw_deg", 0.0))
        self.pitch = math.radians(start.get("pitch_deg", 0.0))
        self.held = set()
        self.objects = {o["id"]: list(o["pose"]["p"]) for o in room["objects"] if o["grabbable"]}
        self.holding = {}           # effector -> object id

    def key(self, name, down):
        (self.held.add if down else self.held.discard)(KEYS[name])

    def mouse(self, dx, dy):
        self.yaw -= dx * MOUSE_RAD_PER_PX
        self.pitch = max(-PITCH_LIMIT, min(PITCH_LIMIT, self.pitch - dy * MOUSE_RAD_PER_PX))

    def tick(self):
        h = self.held
        self.yaw += (("turn_left" in h) - ("turn_right" in h)) * TURN_RATE * TICK_S
        self.pitch += (("look_up" in h) - ("look_down" in h)) * TURN_RATE * TICK_S
        self.pitch = max(-PITCH_LIMIT, min(PITCH_LIMIT, self.pitch))
        fwd = (("forward" in h) - ("back" in h)) * WALK_SPEED * TICK_S
        side = (("right" in h) - ("left" in h)) * WALK_SPEED * TICK_S
        # yaw 0 faces -Z; positive yaw turns left
        self.x += -math.sin(self.yaw) * fwd + math.cos(self.yaw) * side
        self.z += -math.cos(self.yaw) * fwd - math.sin(self.yaw) * side
        lo, hi = self.room["bounds"]["min"], self.room["bounds"]["max"]
        self.x = max(lo[0] + WALL_MARGIN, min(hi[0] - WALL_MARGIN, self.x))
        self.z = max(lo[2] + WALL_MARGIN, min(hi[2] - WALL_MARGIN, self.z))

    def head(self):
        return [self.x, self.height, self.z]

    def forward(self):
        return qrot(q_yaw_pitch(self.yaw, self.pitch), [0.0, 0.0, -1.0])

    def nearest_object(self, max_dist=None, exclude=()):
        """The object closest to the line of sight (smallest angle), or None."""
        best = None
        f, head = self.forward(), self.head()
        for oid, p in sorted(self.objects.items()):
            if oid in exclude:
                continue
            d = vsub(p, head)
            dist = vnorm(d)
            if dist < 1e-6 or (max_dist is not None and dist > max_dist):
                continue
            ang = math.acos(max(-1.0, min(1.0, vdot(d, f) / dist)))
            if best is None or ang < best[0]:
                best = (ang, oid)
        return best[1] if best else None

    def carry_point(self):
        f = qrot(q_yaw_pitch(self.yaw, 0.0), [0.0, 0.0, -1.0])
        p = vadd(self.head(), vscale(f, CARRY_AHEAD_M))
        return [round(p[0], 4), round(self.height - CARRY_BELOW_M, 4), round(p[2], 4)]


class DriveSession:
    """Feeds input events to the model tick by tick and collects the scenario.

    Tick k covers the time from (k - 1) * TICK_MS up to, not including, k * TICK_MS. The events
    of a tick are applied in order, then the model moves one step. The live tool and the
    conversion of a saved log both go through this class, and the rule is written so that
    both agree: an event stamped t can only arrive after every tick ending at or before t
    has already run."""

    def __init__(self, room, start=None):
        self.model = DriveModel(room, start)
        m = self.model
        self.points = [[0.0, m.x, m.z, math.degrees(m.yaw), math.degrees(m.pitch)]]
        self.timeline = []
        self.notes = []
        self.busy = {}              # effector / "gaze" / ... -> time until which it is busy
        self.pending = []
        self.ticks = 0

    def feed(self, ev):
        check_event(ev)
        if self.pending and ev["t"] < self.pending[-1]["t"]:
            raise DriveError("input events must be in time order")
        self.pending.append(ev)

    def _act(self, t, who, step, dur):
        t0 = max(t, self.busy.get(who, 0.0))
        self.timeline.append({"at": round(t0, 4), "dur": dur, **step})
        self.busy[who] = t0 + dur

    def _apply(self, ev):
        model, t = self.model, ev["t"] / 1000.0
        if "mouse" in ev:
            model.mouse(*ev["mouse"])
            return
        if "key" not in ev:
            return
        action = KEYS[ev["key"]]
        model.key(ev["key"], ev["down"])
        if not ev["down"]:
            return
        if action == "look":
            oid = model.nearest_object()
            if oid:
                self._act(t, "gaze", {"do": "look", "object": oid}, 0.4)
        elif action == "look_ahead":
            self._act(t, "gaze", {"do": "look"}, 0.4)
        elif action in ("grab_hand", "grab_ctrl"):
            eff = "hand_right" if action == "grab_hand" else "ctrl_left"
            oid = model.nearest_object(REACH_M, exclude=set(model.holding.values()))
            if eff in model.holding:
                self.notes.append(f"{t:.2f} s: {eff} already holds {model.holding[eff]}")
            elif not oid:
                self.notes.append(f"{t:.2f} s: nothing within {REACH_M} m to grab")
            else:
                self._act(t, eff, {"do": "grab", "effector": eff, "object": oid}, 0.9)
                model.holding[eff] = oid
        elif action in ("carry_hand", "carry_ctrl"):
            eff = "hand_right" if action == "carry_hand" else "ctrl_left"
            if eff not in model.holding:
                self.notes.append(f"{t:.2f} s: {eff} holds nothing to carry")
            else:
                to = model.carry_point()
                self._act(t, eff, {"do": "carry", "effector": eff, "to": to}, 0.8)
                model.objects[model.holding[eff]] = to
        elif action in ("release_hand", "release_ctrl"):
            eff = "hand_right" if action == "release_hand" else "ctrl_left"
            if eff not in model.holding:
                self.notes.append(f"{t:.2f} s: {eff} holds nothing to release")
            else:
                self._act(t, eff, {"do": "release", "effector": eff}, 0.6)
                del model.holding[eff]
        elif action == "button":
            self._act(t, "button", {"do": "press", "effector": "ctrl_right", "button": "primary"}, 0.2)
        elif action == "trigger":
            self._act(t, "trigger", {"do": "trigger", "effector": "ctrl_right", "value": 1.0}, 0.15)
            self._act(t, "trigger", {"do": "trigger", "effector": "ctrl_right", "value": 0.0}, 0.15)

    def advance(self, t_s):
        """Run every tick that ends at or before t_s (seconds)."""
        while (self.ticks + 1) * TICK_MS <= t_s * 1000.0 + 1e-6:
            self.ticks += 1
            t_end = self.ticks * TICK_S
            while self.pending and self.pending[0]["t"] < self.ticks * TICK_MS:
                self._apply(self.pending.pop(0))
            m = self.model
            m.tick()
            self.points.append([round(t_end, 6), round(m.x, 6), round(m.z, 6), round(math.degrees(m.yaw), 6),
                                round(math.degrees(m.pitch), 6)])

    def scenario(self, name="drive", rate_hz=72):
        p0 = self.points[0]
        return {"name": name, "rate_hz": rate_hz,
                "start": {"pos": [p0[1], p0[2]], "yaw_deg": p0[3], "pitch_deg": p0[4], "height": self.model.height},
                "steps": [{"do": "track", "points": self.points}] if len(self.points) > 1 else [],
                "timeline": self.timeline, "tail": 1.0}


def to_scenario(room, events, *, name="drive", rate_hz=72, start=None):
    """Run the model over an input log. Returns (scenario, notes); notes say which key
    presses had no effect (nothing in reach, nothing held, ...). Events after the "end"
    event are ignored."""
    for i, ev in enumerate(events):
        check_event(ev, f"event {i}")
    events = sorted(events, key=lambda e: e["t"])
    end_ms = next((e["t"] for e in events if e.get("end")), events[-1]["t"] if events else 0.0)
    session = DriveSession(room, start)
    for ev in events:
        if ev["t"] <= end_ms:
            session.feed(ev)
    session.advance(math.ceil(end_ms / TICK_MS) * TICK_S)
    return session.scenario(name, rate_hz), session.notes
