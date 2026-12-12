#!/usr/bin/env python3
"""Generate a synthetic MR camera recording for stage B18c, and check the
model's reprojection against an independent implementation of the same rule.

Specification: stages/stageB/docs/b18-mr-model.md section 2. Conventions:
docs/simulator/conventions.md (the `camera` and `head` streams, the frames,
simulated time in integer ns, camera frame numbers from 1).

EVERYTHING HERE IS SYNTHETIC AND AN EXPERIMENTAL CONVENTION. The intrinsics,
the extrinsics and the plane distance are invented numbers chosen so results
can be worked out by hand; they are NOT a stock calibration and NOT derived
from any device. No stock or per-unit calibration data belongs in this repo.

A recording directory holds
    calib.json      {"plane_m": d, "cameras": [...], "eyes": [...]}
    camera.jsonl    one JSON object per line, ascending in sim_time_ns:
                    {"cam_frame": n, "sim_time_ns": t, "camera_id": c,
                     "image": "cam0-000001.ppm", "pose": {"p": [...],
                     "q": [...]}}   (pose = the head pose at exposure)
    head.jsonl      {"sim_time_ns": t, "p": [x,y,z], "q": [x,y,z,w]}
    *.ppm           binary P6, the camera images

The `pose` of a camera record is the head pose at exposure. It is optional:
without it the model looks the exposure pose up in head.jsonl, which is the
same thing as long as a head sample sits exactly at the exposure time.

usage:
    mr-camgen.py write <dir> [--frames N] [--hz 72|90] [--w W] [--h H]
                             [--pattern marks|dot] [--dot X,Y]
                             [--yaw DEG] [--shift-x M] [--plane M]
                             [--cam-period-ns NS] [--one-camera]
    mr-camgen.py expect <dir> --eye L|R --frame N --panel WxH --point X,Y
    mr-camgen.py selftest
"""

import json
import math
import os
import sys

# ---------------------------------------------------------------- the maths

def quat_mat(q):
    """Rotation matrix of the quaternion (x, y, z, w)."""
    x, y, z, w = q
    return [
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ]


def quat_yaw(deg):
    """Rotation about +Y (up), the OpenXR convention."""
    a = math.radians(deg) / 2.0
    return [0.0, math.sin(a), 0.0, math.cos(a)]


def mat_mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)]
            for i in range(3)]


def mat_vec(a, v):
    return [sum(a[i][k] * v[k] for k in range(3)) for i in range(3)]


def mat_t(a):
    return [[a[j][i] for j in range(3)] for i in range(3)]


def mat_inv(a):
    d = (a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1]) -
         a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0]) +
         a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0]))
    if abs(d) < 1e-12:
        raise ValueError("singular")
    c = [
        [a[1][1] * a[2][2] - a[1][2] * a[2][1],
         a[0][2] * a[2][1] - a[0][1] * a[2][2],
         a[0][1] * a[1][2] - a[0][2] * a[1][1]],
        [a[1][2] * a[2][0] - a[1][0] * a[2][2],
         a[0][0] * a[2][2] - a[0][2] * a[2][0],
         a[0][2] * a[1][0] - a[0][0] * a[1][2]],
        [a[1][0] * a[2][1] - a[1][1] * a[2][0],
         a[0][1] * a[2][0] - a[0][0] * a[2][1],
         a[0][0] * a[1][1] - a[0][1] * a[1][0]],
    ]
    return [[c[i][j] / d for j in range(3)] for i in range(3)]


def pose_mat(pose):
    return quat_mat(pose["q"]), list(pose["p"])


def compose(ra, ta, rb, tb):
    v = mat_vec(ra, tb)
    return mat_mul(ra, rb), [v[i] + ta[i] for i in range(3)]


def invert(r, t):
    ri = mat_t(r)
    v = mat_vec(ri, t)
    return ri, [-v[i] for i in range(3)]


F = [[1.0, 0.0, 0.0], [0.0, -1.0, 0.0], [0.0, 0.0, -1.0]]   # XR -> optical


def homography(calib, eye_idx, cam_idx, head_display, head_expose):
    """K_eye * (R + t n^T / d) * K_cam^-1, the model's rule, written again."""
    eye = calib["eyes"][eye_idx]
    cam = calib["cameras"][cam_idx]
    d = calib["plane_m"]

    rh, th = pose_mat(head_display)
    re, te = pose_mat(eye["pose"])
    ra, ta = compose(rh, th, re, te)            # room <- eye at display
    ri, ti = invert(ra, ta)
    rh, th = pose_mat(head_expose)
    rc, tc = pose_mat(cam["pose"])
    rb, tb = compose(rh, th, rc, tc)            # room <- cam at exposure
    rr, tt = compose(ri, ti, rb, tb)            # eye  <- cam

    ropt = mat_mul(mat_mul(F, rr), F)
    topt = mat_vec(F, tt)
    m = [row[:] for row in ropt]
    for i in range(3):
        m[i][2] += topt[i] / d

    ke = [[eye["fx"], 0, eye["cx"]], [0, eye["fy"], eye["cy"]], [0, 0, 1]]
    kc = [[cam["fx"], 0, cam["cx"]], [0, cam["fy"], cam["cy"]], [0, 0, 1]]
    return mat_mul(mat_mul(ke, m), mat_inv(kc)), m, ke, kc


def eye_to_cam(calib, eye_idx, cam_idx, head_display, head_expose, ex, ey):
    """Where eye pixel (ex, ey) samples the camera image. The model's rule."""
    _, m, ke, kc = homography(calib, eye_idx, cam_idx, head_display,
                              head_expose)
    eye = calib["eyes"][eye_idx]
    cam = calib["cameras"][cam_idx]
    v = [(ex - eye["cx"]) / eye["fx"], (ey - eye["cy"]) / eye["fy"], 1.0]
    u = mat_vec(mat_inv(m), v)
    if u[2] <= 1e-9:
        return None
    return (math.floor(cam["fx"] * (u[0] / u[2]) + cam["cx"]),
            math.floor(cam["fy"] * (u[1] / u[2]) + cam["cy"]))


# ------------------------------------------------------------- the files

def interval_ns(hz):
    return 11111111 if hz == 90 else 13888889


def ppm(path, w, h, rows):
    with open(path, "wb") as f:
        f.write(b"P6\n%d %d\n255\n" % (w, h))
        for r in rows:
            f.write(bytes(r))


def pattern_marks(w, h, n):
    """A frame-number mark: row 0 carries n in 8-pixel cells, plus a ramp."""
    rows = []
    for y in range(h):
        r = bytearray(w * 3)
        for x in range(w):
            o = x * 3
            if y == 0:
                bit = (n >> ((x // 8) % 16)) & 1
                r[o] = r[o + 1] = r[o + 2] = 255 if bit else 0
            else:
                r[o] = x % 256
                r[o + 1] = y % 256
                r[o + 2] = (n * 7) % 256
        rows.append(r)
    return rows


def pattern_dot(w, h, n, dot):
    """Black with one white pixel: the control point for the reprojection."""
    rows = []
    for y in range(h):
        r = bytearray(w * 3)
        if y == dot[1]:
            o = dot[0] * 3
            r[o] = r[o + 1] = r[o + 2] = 255
        rows.append(r)
    return rows


def calib_default(w, h, plane, one_camera=False):
    """Invented, hand-chosen numbers. NOT a stock calibration."""
    fx = fy = float(w)                  # a 90-degree-ish field, round numbers
    cx, cy = w / 2.0, h / 2.0
    cams = [{
        "id": 0, "w": w, "h": h, "fx": fx, "fy": fy, "cx": cx, "cy": cy,
        "pose": {"p": [-0.032, 0.0, 0.0], "q": [0.0, 0.0, 0.0, 1.0]},
    }]
    if not one_camera:
        cams.append({
            "id": 1, "w": w, "h": h, "fx": fx, "fy": fy, "cx": cx, "cy": cy,
            "pose": {"p": [0.032, 0.0, 0.0], "q": [0.0, 0.0, 0.0, 1.0]},
        })
    eyes = [{
        "w": w, "h": h, "fx": fx, "fy": fy, "cx": cx, "cy": cy,
        "pose": {"p": [-0.032, 0.0, 0.0], "q": [0.0, 0.0, 0.0, 1.0]},
    }, {
        "w": w, "h": h, "fx": fx, "fy": fy, "cx": cx, "cy": cy,
        "pose": {"p": [0.032, 0.0, 0.0], "q": [0.0, 0.0, 0.0, 1.0]},
    }]
    return {"note": "SYNTHETIC. invented numbers, not a stock calibration",
            "plane_m": plane, "cameras": cams, "eyes": eyes}


def write_recording(d, frames=3, hz=72, w=64, h=48, pattern="marks",
                    dot=(32, 24), yaw=0.0, shift_x=0.0, plane=2.0,
                    cam_period_ns=None, one_camera=False):
    os.makedirs(d, exist_ok=True)
    calib = calib_default(w, h, plane, one_camera)
    with open("%s/calib.json" % d, "w") as f:
        json.dump(calib, f, indent=1, sort_keys=True)
        f.write("\n")

    iv = interval_ns(hz)
    period = cam_period_ns if cam_period_ns is not None else iv
    n_cam = 1 if one_camera else 2
    cam_lines = []
    head_lines = []

    # The head pose: still at frame 1, then yaw / shift applied linearly per
    # display frame, so every display frame has an exactly known pose.
    for i in range(frames + 2):
        t = i * iv
        head_lines.append({"sim_time_ns": t,
                           "p": [shift_x * i, 0.0, 0.0],
                           "q": quat_yaw(yaw * i)})

    rows_of = (lambda n: pattern_marks(w, h, n)) if pattern == "marks" else \
              (lambda n: pattern_dot(w, h, n, dot))
    n = 0
    t = 0
    while t <= (frames + 1) * iv:
        for cid in range(n_cam):
            n += 1
            name = "cam%d-%06d.ppm" % (cid, n)
            ppm("%s/%s" % (d, name), w, h, rows_of(n))
            # the head pose at exposure, from the same rule as head.jsonl
            i = t // iv
            cam_lines.append({
                "cam_frame": n, "sim_time_ns": t, "camera_id": cid,
                "image": name,
                "pose": {"p": [shift_x * i, 0.0, 0.0], "q": quat_yaw(yaw * i)},
            })
        t += period

    with open("%s/camera.jsonl" % d, "w") as f:
        for r in cam_lines:
            f.write(json.dumps(r, sort_keys=True) + "\n")
    with open("%s/head.jsonl" % d, "w") as f:
        for r in head_lines:
            f.write(json.dumps(r, sort_keys=True) + "\n")
    return calib, cam_lines, head_lines


def load(d):
    """Read a camera frame directory. The recording format calls the time
    field "t" and the camera generator calls it "sim_time_ns": both are
    accepted, and normalised to sim_time_ns here, so a camera directory can be
    part of a recording directory."""
    with open("%s/calib.json" % d) as f:
        calib = json.load(f)

    def recs(name):
        out = []
        for line in open("%s/%s" % (d, name)):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            r = json.loads(line)
            if "sim_time_ns" not in r and "t" in r:
                r["sim_time_ns"] = r["t"]
            out.append(r)
        return out

    return calib, recs("camera.jsonl"), recs("head.jsonl")


def head_at(head, t):
    out = {"p": [0.0, 0.0, 0.0], "q": [0.0, 0.0, 0.0, 1.0]}
    for s in head:
        if s["sim_time_ns"] > t:
            break
        out = {"p": s["p"], "q": s["q"]}
    return out


def pick(cam, cid, t):
    best = None
    for r in cam:
        if r["camera_id"] != cid:
            continue
        if r["sim_time_ns"] > t:
            break
        best = r
    return best


def expect(d, eye, frame_no, panel, point, hz=72, camframe=None):
    """What the model must put at panel pixel `point` of this eye, by the
    independent implementation above. Returns a dict.

    `camframe` forces which camera frame is reprojected instead of taking the
    newest one at or before the display time. That is what a camera stall
    looks like: the frame the eye last got, reprojected for the head pose of
    the display frame it is being shown on (docs/b18-mr-model.md section 4).
    """
    calib, cam, head = load(d)
    eye_idx = 1 if eye.upper() == "R" else 0
    cid = eye_idx if len(calib["cameras"]) > 1 else 0
    iv = interval_ns(hz)
    display = (frame_no - 1) * iv if frame_no >= 1 else 0
    if camframe is not None:
        rec = next((r for r in cam
                    if r["camera_id"] == cid and r["cam_frame"] == camframe),
                   None)
    else:
        rec = pick(cam, cid, display)
    if rec is None:
        return {"camframe": None}
    hd = head_at(head, display)
    he = rec.get("pose") or head_at(head, rec["sim_time_ns"])
    pw, ph = panel
    e = calib["eyes"][eye_idx]
    ex = (point[0] + 0.5) * (e["w"] / pw)
    ey = (point[1] + 0.5) * (e["h"] / ph)
    src = eye_to_cam(calib, eye_idx, cid, hd, he, ex, ey)
    return {"camframe": rec["cam_frame"], "image": rec["image"],
            "expose": rec["sim_time_ns"], "display": display, "src": src}


# ---------------------------------------------------------------- selftest

def selftest():
    import tempfile
    n_fail = 0

    def check(ok, what):
        nonlocal n_fail
        print(("ok   " if ok else "FAIL ") + what)
        if not ok:
            n_fail += 1

    d = tempfile.mkdtemp(prefix="camgen-")
    W = H = 64
    calib, cam, head = write_recording(d, frames=3, w=W, h=H)
    check(len(cam) == 2 * 5, "a 3-frame recording has records for both "
          "cameras (%d)" % len(cam))
    check(all(cam[i]["sim_time_ns"] <= cam[i + 1]["sim_time_ns"]
              for i in range(len(cam) - 1)),
          "camera.jsonl is sorted in simulated time")
    check([r["cam_frame"] for r in cam] == list(range(1, len(cam) + 1)),
          "camera frame numbers run from 1 without a gap")

    # 1. identity poses, K_eye == K_cam  ->  H = I, pixel p maps to pixel p
    r = expect(d, "L", 1, (W, H), (10, 20))
    check(r["src"] == (10, 20),
          "identity poses and equal intrinsics: eye pixel (10,20) samples "
          "camera pixel %s" % (r["src"],))
    check(r["camframe"] == 1 and r["display"] == 0,
          "display frame 1 is shown at t=0 and uses camera frame 1")

    # display frame 2 at 72 Hz: t = 13888889 ns, the second pair of records
    r2 = expect(d, "L", 2, (W, H), (10, 20))
    check(r2["display"] == 13888889 and r2["camframe"] == 3,
          "display frame 2 (t=13888889) uses camera frame 3, the newest at "
          "or before it (%s)" % r2)
    check(expect(d, "R", 2, (W, H), (10, 20))["camframe"] == 4,
          "the right eye takes camera 1, so camera frame 4")

    # 2. pure translation, identity rotation: shift = fx * tx / d pixels
    d2 = tempfile.mkdtemp(prefix="camgen-")
    write_recording(d2, frames=3, w=W, h=H, shift_x=0.05, plane=2.0)
    calib2, cam2, head2 = load(d2)
    # display frame 2: head at display has moved 0.05 m, the exposure pose of
    # camera frame 3 is the same sample, so eye <- cam is still the identity
    r = expect(d2, "L", 2, (W, H), (32, 32))
    check(r["src"] == (32, 32),
          "head and camera move together: no parallax, centre maps to centre")

    # make them differ: use the camera record exposed one frame earlier
    calibx = calib2
    hd = head_at(head2, 13888889)                   # p = [0.05, 0, 0]
    he = head_at(head2, 0)                          # p = [0, 0, 0]
    src = eye_to_cam(calibx, 0, 0, hd, he, 32.5, 32.5)
    # eye <- cam translation in x is -0.05 m (the eye moved right, the
    # camera frame was exposed before). The IMAGE shifts by fx*t/d =
    # 64 * (-0.05) / 2 = -1.6 px, so the SAMPLE position moves the other way.
    want = (math.floor(32.5 + 64 * 0.05 / 2.0), 32)
    check(src == want, "a 0.05 m head shift with the plane at 2 m moves the "
          "sample by fx*t/d = 1.6 px, opposite to the image: %s == %s"
          % (src, want))

    # 3. pure yaw: the centre ray moves by fx * tan(theta)
    d3 = tempfile.mkdtemp(prefix="camgen-")
    write_recording(d3, frames=3, w=W, h=H, yaw=5.0)
    calib3, cam3, head3 = load(d3)
    hd = head_at(head3, 13888889)                   # yawed by 5 degrees
    he = head_at(head3, 0)                          # not yawed
    src = eye_to_cam(calib3, 0, 0, hd, he, 32.5, 32.5)
    shift = 64.0 * math.tan(math.radians(5.0))
    ok = src is not None and abs(abs(src[0] - 32.5) - shift) < 1.0 and \
        src[1] == 32
    check(ok, "a 5-degree yaw moves the centre ray by fx*tan(5deg) = %.2f px "
          "and leaves y alone: %s" % (shift, src))

    # 4. a point behind the camera has no sample
    far = eye_to_cam(calib3, 0, 0,
                     {"p": [0, 0, 0], "q": quat_yaw(179.0)},
                     {"p": [0, 0, 0], "q": [0, 0, 0, 1]}, 32.5, 32.5)
    check(far is None, "a 179-degree yaw puts the centre behind the camera, "
          "so there is no sample (%s)" % (far,))

    # 5. the dot pattern is a single pixel
    d4 = tempfile.mkdtemp(prefix="camgen-")
    write_recording(d4, frames=1, w=16, h=16, pattern="dot", dot=(3, 4))
    raw = open("%s/cam0-000001.ppm" % d4, "rb").read()
    body = raw.split(b"255\n", 1)[1]
    lit = [i // 3 for i in range(0, len(body), 3) if body[i] == 255]
    check(lit == [4 * 16 + 3], "the dot pattern lights exactly pixel (3,4)")

    # 6. 90 Hz
    d5 = tempfile.mkdtemp(prefix="camgen-")
    write_recording(d5, frames=2, hz=90, w=16, h=16)
    r = expect(d5, "L", 2, (16, 16), (0, 0), hz=90)
    check(r["display"] == 11111111,
          "at 90 Hz display frame 2 is shown at 11111111 ns (%s)" % r)

    # 7. a camera period longer than the display interval -> reuse
    d6 = tempfile.mkdtemp(prefix="camgen-")
    write_recording(d6, frames=4, w=16, h=16, cam_period_ns=3 * 13888889)
    a = expect(d6, "L", 2, (16, 16), (0, 0))["camframe"]
    b = expect(d6, "L", 3, (16, 16), (0, 0))["camframe"]
    check(a == b == 1, "a camera slower than the display reuses the same "
          "camera frame (%s, %s)" % (a, b))

    # 8. camframe= forces the reprojected frame (what a stall shows): the old
    #    frame against the NEW display frame's head pose, which is not the
    #    same thing as the old frame's own panel
    d7 = tempfile.mkdtemp(prefix="camgen-")
    write_recording(d7, frames=4, w=16, h=16, pattern="dot", dot=(8, 8),
                    yaw=5.0, one_camera=True)
    held = expect(d7, "L", 3, (16, 16), (8, 8), camframe=1)
    live = expect(d7, "L", 3, (16, 16), (8, 8))
    own = expect(d7, "L", 1, (16, 16), (8, 8), camframe=1)
    check(held["camframe"] == 1 and held["expose"] == 0 and
          held["display"] == 2 * 13888889,
          "camframe=1 reprojects camera frame 1 at display frame 3's time "
          "(%s)" % held)
    check(live["camframe"] == 3 and held["src"] != live["src"],
          "...which is not the frame that display frame 3 would use by "
          "itself (%s vs %s)" % (held, live))
    check(held["src"] != own["src"],
          "...and with the head yawing it does not map like camera frame 1 "
          "did on its own display frame either (%s vs %s)" % (held, own))

    print("# %d checks, %d failed" % (7 + 9 + 3, n_fail))
    return 1 if n_fail else 0


# -------------------------------------------------------------------- main

def main(argv):
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd = argv[1]
    if cmd == "selftest":
        return selftest()
    if cmd == "write":
        d = argv[2]
        kw = {}
        i = 3
        while i < len(argv):
            a = argv[i]
            v = argv[i + 1] if i + 1 < len(argv) else ""
            if a == "--frames":
                kw["frames"] = int(v)
            elif a == "--hz":
                kw["hz"] = int(v)
            elif a == "--w":
                kw["w"] = int(v)
            elif a == "--h":
                kw["h"] = int(v)
            elif a == "--pattern":
                kw["pattern"] = v
            elif a == "--dot":
                kw["dot"] = tuple(int(x) for x in v.split(","))
            elif a == "--yaw":
                kw["yaw"] = float(v)
            elif a == "--shift-x":
                kw["shift_x"] = float(v)
            elif a == "--plane":
                kw["plane"] = float(v)
            elif a == "--cam-period-ns":
                kw["cam_period_ns"] = int(v)
            elif a == "--one-camera":
                kw["one_camera"] = True
                i += 1
                continue
            else:
                print("unknown option %s" % a)
                return 2
            i += 2
        write_recording(d, **kw)
        print(d)
        return 0
    if cmd == "expect":
        d = argv[2]
        eye, frame, panel, point, hz = "L", 1, None, (0, 0), 72
        i = 3
        while i < len(argv):
            a, v = argv[i], argv[i + 1]
            if a == "--eye":
                eye = v
            elif a == "--frame":
                frame = int(v)
            elif a == "--panel":
                panel = tuple(int(x) for x in v.split("x"))
            elif a == "--point":
                point = tuple(int(x) for x in v.split(","))
            elif a == "--hz":
                hz = int(v)
            i += 2
        print(json.dumps(expect(d, eye, frame, panel, point, hz),
                         sort_keys=True))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
