"""Reference for the room renderer: what colour one pixel should have.

Written from the drawing rules in simulator/docs/camera.md, not from the C code of
render/psl_roomrender.h, and used to check rendered images pixel by pixel
(`psl-sim check-render`). Slow (pure Python), so it is only asked about sampled pixels.
"""
import math

from .mathx import q_axis_angle, qrot, qrot_inv, vcross, vdot, vsub

NORMAL, GAZED, HELD = 0, 1, 2
FACE_SHADE = {(1, 1): 256, (1, -1): 112, (0, 1): 200, (0, -1): 200, (2, 1): 160, (2, -1): 160}
GREY = [128, 128, 128]


def shade(color, k):
    return [(c * k) >> 8 for c in color]


class Scene:
    def __init__(self, room):
        self.planes = [p for p in room["planes"]]
        self.boxes = []         # dicts: id, center, half, q, color, state
        for f in room["furniture"]:
            self.boxes.append({"id": f["id"], "center": f["center"], "half": [s / 2.0 for s in f["size"]],
                               "q": q_axis_angle([0.0, 1.0, 0.0], f["yaw"]), "color": f.get("color", GREY),
                               "state": NORMAL})
        self.objects = {}
        for o in room["objects"]:
            b = {"id": o["id"], "center": list(o["pose"]["p"]), "half": [s / 2.0 for s in o["size"]],
                 "q": list(o["pose"]["q"]), "color": o.get("color", GREY), "state": NORMAL}
            self.boxes.append(b)
            self.objects[o["id"]] = b

    def place(self, poses, gaze=None, held=()):
        """Object poses {id: (p, q)} and which object is gazed at / which are held."""
        for oid, (p, q) in poses.items():
            b = self.objects[oid]
            b["center"], b["q"] = list(p), list(q)
            b["state"] = HELD if oid in held else GAZED if oid == gaze else NORMAL


class View:
    """A camera: pose in the room, the tangents of the frustum edges, image size."""

    def __init__(self, p, q, tan_left, tan_right, tan_up, tan_down, w, h):
        self.p, self.q = p, q
        self.tl, self.tr, self.tu, self.td, self.w, self.h = tan_left, tan_right, tan_up, tan_down, w, h

    @classmethod
    def from_fov(cls, p, q, fov, w, h):
        """fov: OpenXR angles [left, right, up, down] in radians."""
        return cls(p, q, math.tan(fov[0]), math.tan(fov[1]), math.tan(fov[2]), math.tan(fov[3]), w, h)

    def ray(self, i, j):
        x = self.tl + (i + 0.5) / self.w * (self.tr - self.tl)
        y = self.tu + (j + 0.5) / self.h * (self.td - self.tu)
        return qrot(self.q, [x, y, -1.0])

    def project(self, point):
        """Continuous pixel coordinates of a room point, or None when it is behind the camera."""
        c = qrot_inv(self.q, vsub(point, self.p))
        if c[2] >= -1e-9:
            return None
        return ((c[0] / -c[2] - self.tl) / (self.tr - self.tl) * self.w,
                (c[1] / -c[2] - self.tu) / (self.td - self.tu) * self.h)


def pixel(scene, view, i, j):
    """(rgb, what) for pixel (i, j): what is a plane id, a box id, or None for nothing."""
    d = view.ray(i, j)
    best, rgb, what = float("inf"), [0, 0, 0], None
    for p in scene.planes:
        denom = vdot(d, p["normal"])
        if denom >= -1e-12:
            continue
        t = vdot(vsub(p["center"], view.p), p["normal"]) / denom
        if t <= 1e-9 or t >= best:
            continue
        hit = [view.p[k] + t * d[k] - p["center"][k] for k in range(3)]
        a, c = vdot(hit, p["u"]), vdot(hit, vcross(p["normal"], p["u"]))
        ha, hc = p["extent"][0] / 2.0, p["extent"][1] / 2.0
        if abs(a) > ha or abs(c) > hc:
            continue
        k = 256
        if p["kind"] == "floor":
            if (math.floor((a + ha) * 2.0) + math.floor((c + hc) * 2.0)) % 2:
                k = 176
        elif p["kind"] == "wall":
            if c + hc < 0.10:
                k = 96
            elif (a + ha) - math.floor(a + ha) < 0.04:
                k = 200
        best, rgb, what = t, shade(p.get("color", GREY), k), p["id"]
    for b in scene.boxes:
        o = qrot_inv(b["q"], vsub(view.p, b["center"]))
        ld = qrot_inv(b["q"], d)
        tmin, tmax, axis, ok = 1e-9, best, None, True
        for a in range(3):
            if abs(ld[a]) < 1e-12:
                if abs(o[a]) > b["half"][a]:
                    ok = False
                    break
                continue
            t1, t2 = (-b["half"][a] - o[a]) / ld[a], (b["half"][a] - o[a]) / ld[a]
            if t1 > t2:
                t1, t2 = t2, t1
            if t1 > tmin:
                tmin, axis = t1, a
            tmax = min(tmax, t2)
            if tmin > tmax:
                ok = False
                break
        if not ok or axis is None:
            continue
        local = [o[k] + tmin * ld[k] for k in range(3)]
        color = list(b["color"])
        if b["state"] == HELD:
            color = [255 - c for c in color]
        elif b["state"] == GAZED:
            a1, a2 = (axis + 1) % 3, (axis + 2) % 3
            m = min(b["half"][a1], b["half"][a2]) * 0.3
            if abs(local[a1]) > b["half"][a1] - m or abs(local[a2]) > b["half"][a2] - m:
                color = [255, 255, 255]
        best, rgb, what = tmin, shade(color, FACE_SHADE[(axis, 1 if local[axis] > 0 else -1)]), b["id"]
    return rgb, what
