"""Recording directories (psl-recording, version 1). See simulator/docs/recording-format.md.

A recording is a directory with manifest.json, room.json and one JSON Lines file per stream.
Input streams (head, imu, gaze, hands, controllers, scenario) are generated from a trajectory.
A replay run writes another directory of the same shape whose streams are outputs (events,
obs_*, drv_*), and whose manifest names the recording it replayed.
"""
import hashlib
import json
import math
import os
import shutil

from . import FORMAT_VERSION, room as room_mod

RECORDING_FORMAT = "psl-recording"
INPUT_STREAMS = ("head", "imu", "gaze", "hands", "controllers", "scenario")
OUTPUT_STREAMS = ("events", "obs_head", "obs_views", "obs_gaze", "obs_hands", "obs_controllers", "drv_imu",
                  "drv_events", "camera")
# Environment events a scenario can schedule (stream "scenario"), with the meaning of "value".
SCENARIO_TYPES = {
    "thermal": "temperature the IMU reports from now on, degrees C",
    "throttle": "the tracking queues are updated only every value-th frame (1 = every frame)",
    "ipd": "hardware interpupillary distance from now on, millimetres",
    "sleep": "the headset goes to sleep (marker; what is lost is in the other streams)",
    "wake": "the headset wakes up (marker)",
}
HAND_JOINTS = 26
SIDES = ("left", "right")
# Bit i of a controller's button mask (same order as the pico_swan driver's own assignment).
BUTTONS = ("primary", "secondary", "menu", "system", "thumbstick", "primary_touch", "secondary_touch",
           "trigger_touch", "thumbstick_touch")


class RecordingError(ValueError):
    pass


def stream_role(name):
    """input: generated from the trajectory. expect: what a replay should report (generated too).
    output: written by a replay."""
    if name in INPUT_STREAMS:
        return "input"
    return "expect" if name.startswith("expect_") else "output"


def dump_line(rec):
    return json.dumps(rec, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def inputs_digest(streams):
    """One digest over all input streams of a manifest (order fixed by INPUT_STREAMS)."""
    h = hashlib.sha256()
    for name in INPUT_STREAMS:
        if name in streams and streams[name].get("role") == "input":
            h.update(f"{name}:{streams[name]['sha256']}\n".encode())
    return h.hexdigest()


def write_stream(path, records):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for rec in records:
            f.write(dump_line(rec))
            f.write("\n")


def read_stream(path):
    out = []
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            if not line.endswith("\n"):
                raise RecordingError(f"{path}:{n}: last line is not terminated")
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError as e:
                raise RecordingError(f"{path}:{n}: {e}") from None
    return out


def write(directory, room_path, streams, *, kind="recording", name="", advance="frame", frame_interval_ns,
          frames, duration_ns, extra=None):
    """Write a recording. streams: {name: list of records}. The room file is copied in."""
    if advance not in ("frame", "realtime"):
        raise RecordingError("advance must be frame or realtime")
    os.makedirs(directory, exist_ok=True)
    room_dst = os.path.join(directory, "room.json")
    if os.path.abspath(room_path) != os.path.abspath(room_dst):
        shutil.copyfile(room_path, room_dst)
    entries = {}
    for sname, records in streams.items():
        role = stream_role(sname)
        fname = sname + ".jsonl"
        write_stream(os.path.join(directory, fname), records)
        entries[sname] = {"file": fname, "role": role, "count": len(records),
                          "sha256": sha256_file(os.path.join(directory, fname))}
    manifest = {
        "format": RECORDING_FORMAT,
        "version": FORMAT_VERSION,
        "kind": kind,
        "name": name,
        "room": {"file": "room.json", "sha256": room_mod.digest(room_dst)},
        "advance": advance,
        "frame_interval_ns": int(frame_interval_ns),
        "frames": int(frames),
        "duration_ns": int(duration_ns),
        "streams": entries,
    }
    if kind == "recording":
        manifest["inputs_sha256"] = inputs_digest(entries)
    if extra:
        manifest.update(extra)
    write_manifest(directory, manifest)
    return manifest


def write_manifest(directory, manifest):
    with open(os.path.join(directory, "manifest.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(manifest, f, indent=1, ensure_ascii=False, allow_nan=False)
        f.write("\n")


class Recording:
    def __init__(self, directory):
        self.dir = directory
        try:
            with open(os.path.join(directory, "manifest.json"), encoding="utf-8") as f:
                self.manifest = json.load(f)
        except (OSError, json.JSONDecodeError) as e:
            raise RecordingError(f"{directory}: cannot read manifest.json: {e}") from None
        if self.manifest.get("format") != RECORDING_FORMAT or self.manifest.get("version") != FORMAT_VERSION:
            raise RecordingError(f"{directory}: not a psl-recording version 1")
        self._cache = {}

    @property
    def streams(self):
        return self.manifest["streams"]

    def path(self, sname):
        return os.path.join(self.dir, self.streams[sname]["file"])

    def stream(self, sname):
        if sname not in self._cache:
            self._cache[sname] = read_stream(self.path(sname))
        return self._cache[sname]

    def room_path(self):
        return os.path.join(self.dir, self.manifest["room"]["file"])

    def room(self):
        return room_mod.load(self.room_path())


# ---------------------------------------------------------------- validation

def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _vec(v, n):
    return isinstance(v, list) and len(v) == n and all(_num(x) for x in v)


def _quat(v):
    return _vec(v, 4) and abs(math.sqrt(sum(c * c for c in v)) - 1.0) < 1e-6


def _check_head(r):
    if not (_vec(r.get("p"), 3) and _quat(r.get("q")) and _vec(r.get("v"), 3) and _vec(r.get("w"), 3)):
        return "needs p[3], unit q[4], v[3], w[3]"
    for k in ("a", "dw"):
        if k in r and not _vec(r[k], 3):
            return f"{k} must have 3 numbers"
    if not isinstance(r.get("tracked", True), bool):
        return "tracked must be a boolean"
    return None


def _check_imu(r):
    return None if _vec(r.get("acc"), 3) and _vec(r.get("gyro"), 3) else "needs acc[3] and gyro[3]"


def _check_gaze(r):
    if not isinstance(r.get("valid"), bool) or not _vec(r.get("dir"), 3):
        return "needs dir[3] and valid"
    if r["valid"] and abs(math.sqrt(sum(c * c for c in r["dir"])) - 1.0) > 1e-6:
        return "dir must be a unit vector"
    return None


def _check_pose(p):
    return isinstance(p, dict) and _vec(p.get("p"), 3) and _quat(p.get("q"))


def _check_hands(r):
    for side in SIDES:
        h = r.get(side)
        if not isinstance(h, dict) or not isinstance(h.get("tracked"), bool):
            return f"{side}: needs tracked"
        if not h["tracked"]:
            continue
        if not _check_pose(h.get("wrist")):
            return f"{side}: needs wrist pose"
        j = h.get("joints")
        if not (isinstance(j, list) and len(j) == HAND_JOINTS and all(_vec(x, 7) for x in j)):
            return f"{side}: needs {HAND_JOINTS} joints of 7 numbers"
        if any(abs(math.sqrt(sum(c * c for c in x[3:])) - 1.0) > 1e-6 for x in j):
            return f"{side}: joint orientation is not a unit quaternion"
        if not _num(h.get("pinch")) or not 0.0 <= h["pinch"] <= 1.0:
            return f"{side}: pinch must be in 0..1"
    return None


def _check_controllers(r):
    for side in SIDES:
        c = r.get(side)
        if not isinstance(c, dict) or not isinstance(c.get("tracked"), bool):
            return f"{side}: needs tracked"
        b = c.get("buttons")
        if not (isinstance(b, list) and all(x in BUTTONS for x in b)):
            return f"{side}: buttons must be a list of {BUTTONS}"
        if not (_num(c.get("trigger")) and _num(c.get("squeeze")) and _vec(c.get("stick"), 2)):
            return f"{side}: needs trigger, squeeze, stick[2]"
        if not (0.0 <= c["trigger"] <= 1.0 and 0.0 <= c["squeeze"] <= 1.0 and all(abs(x) <= 1.0 for x in c["stick"])):
            return f"{side}: analog value out of range"
        if c["tracked"] and not (_check_pose(c) and _vec(c.get("v"), 3) and _vec(c.get("w"), 3)):
            return f"{side}: needs p, q, v, w"
        if not isinstance(c.get("connected", True), bool) or (c["tracked"] and not c.get("connected", True)):
            return f"{side}: connected must be a boolean, and a disconnected controller is not tracked"
    return None


def _check_event(r):
    return None if isinstance(r.get("type"), str) and r["type"] else "needs type"


def _check_scenario(r):
    if r.get("type") not in SCENARIO_TYPES:
        return f"type must be one of {sorted(SCENARIO_TYPES)}"
    if r["type"] in ("thermal", "throttle", "ipd"):
        if not _num(r.get("value")):
            return "needs value"
        if r["type"] == "throttle" and (r["value"] < 1 or r["value"] != int(r["value"])):
            return "throttle value must be a whole number >= 1"
        if r["type"] == "ipd" and not 30.0 <= r["value"] <= 120.0:
            return "ipd value is in millimetres"
    return None


_CHECKS = {"head": _check_head, "imu": _check_imu, "gaze": _check_gaze, "hands": _check_hands,
           "controllers": _check_controllers, "events": _check_event, "scenario": _check_scenario,
           "expect_events": _check_event,
           "drv_events": _check_event}


def validate(directory, deep=True):
    """Return a list of problems (empty: the recording is well formed)."""
    problems = []
    try:
        rec = Recording(directory)
    except RecordingError as e:
        return [str(e)]
    m = rec.manifest
    for key in ("kind", "room", "advance", "frame_interval_ns", "frames", "duration_ns", "streams"):
        if key not in m:
            problems.append(f"manifest: missing {key}")
    if problems:
        return problems
    if m["advance"] not in ("frame", "realtime"):
        problems.append("manifest: advance must be frame or realtime")
    if not isinstance(m["frame_interval_ns"], int) or m["frame_interval_ns"] <= 0:
        problems.append("manifest: frame_interval_ns must be a positive integer")
    try:
        if room_mod.digest(rec.room_path()) != m["room"]["sha256"]:
            problems.append("room file digest does not match the manifest")
        rec.room()
    except (OSError, ValueError, KeyError) as e:
        problems.append(f"room file: {e}")
    if m["kind"] == "recording":
        for need in ("head", "imu", "gaze", "hands", "controllers"):
            if need not in m["streams"]:
                problems.append(f"manifest: input stream {need} is missing")
        if m.get("inputs_sha256") != inputs_digest(m["streams"]):
            problems.append("manifest: inputs_sha256 does not match the stream digests")
    for sname, entry in sorted(m["streams"].items()):
        want_role = stream_role(sname)
        if entry.get("role") != want_role:
            problems.append(f"{sname}: role must be {want_role}")
        path = os.path.join(directory, entry.get("file", ""))
        if not os.path.isfile(path):
            problems.append(f"{sname}: file missing")
            continue
        if sha256_file(path) != entry.get("sha256"):
            problems.append(f"{sname}: digest does not match the manifest")
            continue
        if not deep:
            continue
        try:
            records = rec.stream(sname)
        except RecordingError as e:
            problems.append(str(e))
            continue
        if len(records) != entry.get("count"):
            problems.append(f"{sname}: {len(records)} records, manifest says {entry.get('count')}")
        check = _CHECKS.get(sname)
        last_t = None
        for i, r in enumerate(records):
            t = r.get("t") if isinstance(r, dict) else None
            if not isinstance(t, int) or isinstance(t, bool) or t < 0:
                problems.append(f"{sname}[{i}]: t must be a non-negative integer (ns)")
                break
            if last_t is not None and t < last_t:
                problems.append(f"{sname}[{i}]: simulation time goes backwards")
                break
            last_t = t
            why = check(r) if check else None
            if why:
                problems.append(f"{sname}[{i}]: {why}")
                break
        if records and last_t is not None and sname in INPUT_STREAMS and last_t > m["duration_ns"]:
            problems.append(f"{sname}: records after duration_ns")
    return problems
