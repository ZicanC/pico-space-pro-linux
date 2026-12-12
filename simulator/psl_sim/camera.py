"""Camera frames of the virtual room for a recording.

Writes a camera directory in the layout the Vivian model of Stage B reads
(stages/stageB/docs/b18-mr-model.md, section 2):

    calib.json    {"plane_m": d, "cameras": [...], "eyes": [...]}
    camera.jsonl  {"cam_frame": n, "sim_time_ns": t, "camera_id": c, "image": "...", "pose": {...}}
    head.jsonl    {"sim_time_ns": t, "p": [...], "q": [...]}
    cam<c>-<n>.ppm

The images are rendered by simulator/render/psl-camrender (a deterministic ray caster) from
the room file, the head stream and the objects' poses over time. The calibration is
synthetic: round numbers chosen so pixels can be worked out by hand. It is not a stock
calibration and not taken from any device.
"""
import json
import os
import shutil
import subprocess
import tempfile

from . import expect, interact
from .mathx import pose_mul, q_axis_angle
from .recording import Recording, RecordingError, dump_line

PATTERNS = {"floor": 1, "wall": 2}      # psl_roomrender.h: checker, stripes
STAGE_B_MAX_RECORDS = 4096              # the Vivian model reads at most this many lines per file
GREY = [128, 128, 128]


def default_calib(w=320, h=240, plane_m=2.0):
    """Two forward-looking pinhole cameras 64 mm apart and two eyes at the same places.
    fx = fy = w and the principal point in the centre, as stages/stageB/userspace/tools/
    mr-camgen.py does. Invented numbers."""
    def one(x, extra=None):
        d = {"w": w, "h": h, "fx": float(w), "fy": float(w), "cx": w / 2.0, "cy": h / 2.0,
             "pose": {"p": [x, 0.0, 0.0], "q": [0.0, 0.0, 0.0, 1.0]}}
        d.update(extra or {})
        return d
    return {"note": "SYNTHETIC. invented numbers, not a stock calibration",
            "plane_m": plane_m,
            "cameras": [one(-0.032, {"id": 0}), one(0.032, {"id": 1})],
            "eyes": [one(-0.032), one(0.032)]}


def _hex(values):
    return " ".join(float(v).hex() for v in values)


def scene_lines(room):
    """The static scene of a job file, and the box index of every object."""
    lines = []
    for p in room["planes"]:
        c = p.get("color", GREY)
        lines.append(f"plane {PATTERNS.get(p['kind'], 0)} {c[0]} {c[1]} {c[2]} "
                     f"{_hex(p['center'])} {_hex(p['normal'])} {_hex(p['u'])} {_hex(p['extent'])}")
    index = {}
    for f in room["furniture"]:
        c = f.get("color", GREY)
        lines.append(f"box 0 {c[0]} {c[1]} {c[2]} {_hex(f['center'])} {_hex(f['size'])} "
                     f"{_hex(q_axis_angle([0.0, 1.0, 0.0], f['yaw']))}")
    for o in room["objects"]:
        c = o.get("color", GREY)
        index[o["id"]] = len(room["furniture"]) + len(index)
        lines.append(f"box 1 {c[0]} {c[1]} {c[2]} {_hex(o['pose']['p'])} {_hex(o['size'])} {_hex(o['pose']['q'])}")
    return lines, index


def frame_line(name, cam, pose, moved):
    """One frame of a job file. pose: (p, q) of the camera in the room. moved: [(box index, p, q)]."""
    parts = [f"frame {name} {cam['w']} {cam['h']} {_hex([cam['fx'], cam['fy'], cam['cx'], cam['cy']])}",
             _hex(pose[0]), _hex(pose[1]), str(len(moved))]
    for idx, p, q in moved:
        parts.append(f"{idx} {_hex(p)} {_hex(q)}")
    return " ".join(parts)


def find_renderer(explicit=None):
    """Path of psl-camrender: given, from PSL_CAMRENDER, or compiled from the source next to
    this package into a temporary directory."""
    path = explicit or os.environ.get("PSL_CAMRENDER")
    if path:
        return path, None
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "render", "psl-camrender.c")
    cc = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if not cc:
        raise RecordingError("no C compiler to build psl-camrender; set PSL_CAMRENDER to a built one")
    tmp = tempfile.mkdtemp(prefix="psl-camrender-")
    out = os.path.join(tmp, "psl-camrender")
    subprocess.run([cc, "-O2", "-o", out, src], check=True)
    return out, tmp


def object_tracks(rec):
    """Per frame: where every object is, which one the gaze rests on and which are held, by
    the interaction rules applied to the recording (see interact.expected_events)."""
    m = rec.manifest
    streams = {n: rec.stream(n) for n in ("head", "imu", "gaze", "hands", "controllers")}
    scenario = rec.stream("scenario") if "scenario" in rec.streams else []
    states = expect.frame_states(m["frames"], m["frame_interval_ns"], scenario)
    tracks = []
    interact.expected_events(rec.room(), expect.observations(streams, states), tracks=tracks)
    return tracks


def render(recording_dir, out_dir, *, calib=None, every=2, renderer=None, keep_job=True):
    """Write the camera directory of a recording. every: one exposure per `every` display
    frames (every camera exposes at the same instants). Returns a summary dict."""
    rec = Recording(recording_dir)
    if rec.manifest.get("kind") != "recording":
        raise RecordingError("camera frames are rendered for recordings, not runs")
    if every < 1:
        raise RecordingError("every must be at least 1")
    room = rec.room()
    calib = calib or default_calib()
    head = rec.stream("head")
    tracks = object_tracks(rec)
    initial = {o["id"]: (o["pose"]["p"], o["pose"]["q"]) for o in room["objects"]}
    scene, index = scene_lines(room)

    os.makedirs(out_dir, exist_ok=True)
    job, cam_lines = list(scene), []
    n = 0
    for k in range(0, len(head), every):
        h = head[k]
        moved = [(index[oid], p, q) for oid, (p, q) in tracks[k]["poses"].items()
                 if (p, q) != tuple(map(list, initial[oid]))]
        for cam in calib["cameras"]:
            n += 1
            name = "cam%d-%06d.ppm" % (cam["id"], n)
            pose = pose_mul((h["p"], h["q"]), (cam["pose"]["p"], cam["pose"]["q"]))
            job.append(frame_line(name, cam, pose, moved))
            cam_lines.append({"cam_frame": n, "sim_time_ns": h["t"], "camera_id": cam["id"], "image": name,
                              "pose": {"p": h["p"], "q": h["q"]}})
    with open(os.path.join(out_dir, "calib.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(calib, f, indent=1, sort_keys=True)
        f.write("\n")
    with open(os.path.join(out_dir, "camera.jsonl"), "w", encoding="utf-8", newline="\n") as f:
        for r in cam_lines:
            f.write(dump_line(r) + "\n")
    with open(os.path.join(out_dir, "head.jsonl"), "w", encoding="utf-8", newline="\n") as f:
        for h in head:
            f.write(dump_line({"sim_time_ns": h["t"], "p": h["p"], "q": h["q"]}) + "\n")
    job_path = os.path.join(out_dir, "render.job")
    with open(job_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(job) + "\n")

    binary, tmp = find_renderer(renderer)
    try:
        subprocess.run([binary, job_path, out_dir], check=True, stdout=subprocess.DEVNULL)
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)
    if not keep_job:
        os.remove(job_path)
    return {"frames": n, "cameras": len(calib["cameras"]), "exposures": (len(head) + every - 1) // every,
            "head_records": len(head), "inputs_sha256": rec.manifest["inputs_sha256"]}


def read_ppm(path):
    """(w, h, bytes) of a binary PPM written by psl-camrender."""
    with open(path, "rb") as f:
        data = f.read()
    parts = data.split(b"\n", 3)
    if parts[0] != b"P6" or parts[2] != b"255":
        raise RecordingError(f"{path}: not a binary PPM")
    w, h = (int(x) for x in parts[1].split())
    if len(parts[3]) != w * h * 3:
        raise RecordingError(f"{path}: wrong size")
    return w, h, parts[3]


def pixel(image, x, y):
    w, _, data = image
    o = 3 * (y * w + x)
    return list(data[o:o + 3])
