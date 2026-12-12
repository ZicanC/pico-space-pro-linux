"""What a replay should make visible, derived from a recording.

The back end does not hand every record straight to the application: scheduled events
(thermal, throttle, ipd) change what it writes and when. This module applies the back end's
rules (simulator/docs/backend-replay.md, section 3) and the driver's coupling rules to the
true input streams, giving per frame what the room application should observe and what the
driver should read from the sensor ring. The expected events and `psl-sim check` use it.
"""
from .mathx import qrot

DEFAULT_TEMPERATURE_C = 30.0
IPD_MIN_MM, IPD_MAX_MM = 50.0, 80.0     # the driver clamps a hardware IPD to this range


def ipd_rounded_m(ipd_mm):
    """IPD as the room application reports it: metres, rounded to 0.1 mm."""
    mm = min(IPD_MAX_MM, max(IPD_MIN_MM, ipd_mm))
    return round(mm * 10.0) / 10000.0


class FrameState:
    __slots__ = ("frame", "t", "temperature", "throttle", "ipd_mm", "source", "asleep")


def frame_states(frames, interval_ns, scenario):
    """State of the back end at every display frame (1-based list index + 1).

    An event takes effect in the first frame whose simulation time is not before the event.
    source: the frame whose head / controller / hand / gaze records the tracking queues hold
    (with a throttle of N the queues are refreshed only when N frames have passed).
    """
    out = []
    temperature, throttle, ipd_mm, asleep = DEFAULT_TEMPERATURE_C, 1, None, False
    pending = sorted(scenario, key=lambda r: r["t"])
    k = 0
    last_pub = None
    for f in range(1, frames + 1):
        t = (f - 1) * interval_ns
        while k < len(pending) and pending[k]["t"] <= t:
            ev = pending[k]
            k += 1
            if ev["type"] == "thermal":
                temperature = float(ev["value"])
            elif ev["type"] == "throttle":
                throttle = int(ev["value"])
            elif ev["type"] == "ipd":
                ipd_mm = float(ev["value"])
            elif ev["type"] == "sleep":
                asleep = True
            elif ev["type"] == "wake":
                asleep = False
        if last_pub is None or f - last_pub >= throttle:
            last_pub = f
        st = FrameState()
        st.frame, st.t, st.temperature, st.throttle, st.ipd_mm, st.source, st.asleep = (
            f, t, temperature, throttle, ipd_mm, last_pub, asleep)
        out.append(st)
    return out


def observations(streams, states):
    """Per frame: what the application should get from OpenXR.

    Yields (state, head, gaze, hands, controllers) where the four records are those of the
    frame the queues hold, with the driver's coupling applied: without a tracked head there
    is no gaze and no hand pose (both are relative to the head); controllers are independent.
    """
    for st in states:
        i = st.source - 1
        head = streams["head"][i]
        head_ok = head.get("tracked", True)
        gaze = dict(streams["gaze"][i])
        gaze["valid"] = gaze["valid"] and head_ok
        hands = {}
        for side in ("left", "right"):
            h = streams["hands"][i][side]
            hands[side] = h if (h["tracked"] and head_ok) else {"tracked": False}
        yield st, head, gaze, hands, streams["controllers"][i]


def expected_imu(streams, states, interval_ns):
    """Sensor events the driver should read: (t, kind, xyz, temperature, sequence) in order.
    Each IMU record is written in the first frame at or after its time, with the
    temperature then in effect; accelerometer first, then gyroscope."""
    out = []
    f = 0
    for seq, rec in enumerate(streams["imu"]):
        while f < len(states) and states[f].t < rec["t"]:
            f += 1
        if f >= len(states):
            break
        out.append((rec["t"], "acc", rec["acc"], states[f].temperature, seq))
        out.append((rec["t"], "gyro", rec["gyro"], states[f].temperature, seq))
    return out


def gaze_ray(head, gaze):
    """Room-frame gaze ray of an observation, or None."""
    if not gaze["valid"]:
        return None
    return head["p"], qrot(head["q"], gaze["dir"])
