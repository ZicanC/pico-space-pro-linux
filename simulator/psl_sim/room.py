"""Virtual room file (psl-room, version 1). See simulator/docs/room-format.md.

The room is generated from the numbers below. It contains no vendor data and no per-device
calibration data.
"""
import hashlib
import json
import math

from . import FORMAT_VERSION
from .mathx import q_axis_angle, qrot, vadd, vcross, vdot, vnorm, vsub

ROOM_FORMAT = "psl-room"


# Colours (8-bit RGB) for renderers: every surface gets its own, so a person and a test can
# both tell walls, floor, furniture and objects apart.
COLORS = {
    "floor": [176, 140, 100], "ceiling": [235, 235, 230],
    "wall.front": [200, 210, 225], "wall.back": [225, 205, 200], "wall.left": [205, 225, 205],
    "wall.right": [225, 225, 200],
    "table": [150, 100, 60], "desk": [110, 90, 130], "shelf": [90, 120, 100], "sofa": [70, 90, 150],
    "cup": [230, 40, 40], "book": [40, 160, 60], "ball": [240, 200, 30], "box": [40, 90, 230],
}


def _plane(pid, kind, center, normal, u, extent):
    p = {"id": pid, "kind": kind, "center": center, "normal": normal, "u": u, "extent": extent}
    if pid in COLORS:
        p["color"] = COLORS[pid]
    return p


def _box_planes(fid, center, size, yaw, faces=("top",)):
    """Planes of a yawed box. Only the faces asked for (the top is what things stand on)."""
    q = q_axis_angle([0.0, 1.0, 0.0], yaw)
    hx, hy, hz = size[0] / 2.0, size[1] / 2.0, size[2] / 2.0
    table = {
        "top": ([0.0, hy, 0.0], [0.0, 1.0, 0.0], [1.0, 0.0, 0.0], [size[0], size[2]]),
        "front": ([0.0, 0.0, hz], [0.0, 0.0, 1.0], [1.0, 0.0, 0.0], [size[0], size[1]]),
        "back": ([0.0, 0.0, -hz], [0.0, 0.0, -1.0], [-1.0, 0.0, 0.0], [size[0], size[1]]),
        "left": ([-hx, 0.0, 0.0], [-1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [size[2], size[1]]),
        "right": ([hx, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [size[2], size[1]]),
    }
    out = []
    for face in faces:
        off, n, u, ext = table[face]
        out.append(_plane(f"{fid}.{face}", "furniture", _r(vadd(center, qrot(q, off))), _r(qrot(q, n)),
                          _r(qrot(q, u)), ext))
    return out


def _r(v):
    """Round generated coordinates so the file does not depend on the last bit of libm."""
    return [round(x, 9) + 0.0 for x in v]


def build_room(name="living-room", width=5.0, depth=4.0, height=2.6):
    """A furnished room. Origin: centre of the floor. +X right, +Y up, -Z forward."""
    hw, hd = width / 2.0, depth / 2.0
    planes = [
        _plane("floor", "floor", [0.0, 0.0, 0.0], [0.0, 1.0, 0.0], [1.0, 0.0, 0.0], [width, depth]),
        _plane("ceiling", "ceiling", [0.0, height, 0.0], [0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [width, depth]),
        _plane("wall.front", "wall", [0.0, height / 2, -hd], [0.0, 0.0, 1.0], [1.0, 0.0, 0.0], [width, height]),
        _plane("wall.back", "wall", [0.0, height / 2, hd], [0.0, 0.0, -1.0], [-1.0, 0.0, 0.0], [width, height]),
        _plane("wall.left", "wall", [-hw, height / 2, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, -1.0], [depth, height]),
        _plane("wall.right", "wall", [hw, height / 2, 0.0], [-1.0, 0.0, 0.0], [0.0, 0.0, 1.0], [depth, height]),
    ]
    furniture_spec = [
        # id, kind, centre x/z, size (w, h, d), yaw degrees, faces exported as planes
        ("table", "table", (0.6, -1.2), (1.2, 0.72, 0.7), 0.0, ("top",)),
        ("desk", "desk", (-1.9, -0.6), (0.6, 0.75, 1.4), 0.0, ("top",)),
        ("shelf", "shelf", (1.2, -1.82), (0.9, 1.1, 0.32), 0.0, ("top", "front")),
        ("sofa", "sofa", (-0.4, 1.45), (1.8, 0.45, 0.85), 0.0, ("top",)),
    ]
    furniture = []
    tops = {}
    for fid, kind, (cx, cz), size, yaw_deg, faces in furniture_spec:
        center = [cx, size[1] / 2.0, cz]
        yaw = math.radians(yaw_deg)
        furniture.append({"id": fid, "kind": kind, "color": COLORS[fid], "center": center, "size": list(size),
                          "yaw": yaw,
                          "planes": _box_planes(fid, center, size, yaw, faces)})
        tops[fid] = (cx, size[1], cz)

    def on(fid, dx, dz, size):
        cx, top, cz = tops[fid]
        return [round(cx + dx, 9), round(top + size[1] / 2.0, 9), round(cz + dz, 9)]

    object_spec = [
        # id, kind, support, offset on the support (x, z), size (w, h, d)
        ("cup", "cup", "table", (-0.25, 0.10), (0.08, 0.10, 0.08)),
        ("book", "book", "table", (0.30, 0.05), (0.16, 0.04, 0.22)),
        ("ball", "ball", "shelf", (0.10, 0.02), (0.12, 0.12, 0.12)),
        ("box", "box", "desk", (0.05, -0.30), (0.20, 0.15, 0.20)),
    ]
    objects = []
    for oid, kind, support, (dx, dz), size in object_spec:
        objects.append({"id": oid, "kind": kind, "color": COLORS[oid], "support": support, "grabbable": True,
                        "pose": {"p": on(support, dx, dz, size), "q": [0.0, 0.0, 0.0, 1.0]},
                        "size": list(size)})
    return {
        "format": ROOM_FORMAT,
        "version": FORMAT_VERSION,
        "name": name,
        "units": "m",
        "frame": "right-handed, +X right, +Y up, -Z forward; origin at the centre of the floor",
        "bounds": {"min": [-hw, 0.0, -hd], "max": [hw, height, hd]},
        "planes": planes,
        "furniture": furniture,
        "objects": objects,
    }


def dumps(room):
    return json.dumps(room, indent=1, ensure_ascii=False, allow_nan=False) + "\n"


def write(room, path):
    validate(room)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(dumps(room))


def digest(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def load(path):
    with open(path, encoding="utf-8") as f:
        room = json.load(f)
    validate(room)
    return room


class RoomError(ValueError):
    pass


def _vec(v, n, what):
    if not (isinstance(v, list) and len(v) == n and all(isinstance(x, (int, float)) and math.isfinite(x) for x in v)):
        raise RoomError(f"{what}: expected {n} finite numbers")


def _check_plane(p, what):
    for key in ("id", "kind", "center", "normal", "u", "extent"):
        if key not in p:
            raise RoomError(f"{what}: missing {key}")
    _vec(p["center"], 3, what + ".center")
    _vec(p["normal"], 3, what + ".normal")
    _vec(p["u"], 3, what + ".u")
    _vec(p["extent"], 2, what + ".extent")
    if abs(vnorm(p["normal"]) - 1.0) > 1e-6 or abs(vnorm(p["u"]) - 1.0) > 1e-6:
        raise RoomError(f"{what}: normal and u must be unit vectors")
    if abs(vdot(p["normal"], p["u"])) > 1e-6:
        raise RoomError(f"{what}: u must lie in the plane")
    if min(p["extent"]) <= 0.0:
        raise RoomError(f"{what}: extent must be positive")


def validate(room):
    if room.get("format") != ROOM_FORMAT or room.get("version") != FORMAT_VERSION:
        raise RoomError("not a psl-room version 1 file")
    if room.get("units") != "m":
        raise RoomError("units must be m")
    _vec(room["bounds"]["min"], 3, "bounds.min")
    _vec(room["bounds"]["max"], 3, "bounds.max")
    ids = set()

    def uniq(i, what):
        if not isinstance(i, str) or not i or i in ids:
            raise RoomError(f"{what}: id missing or not unique: {i!r}")
        ids.add(i)

    for what, items in (("planes", room["planes"]), ("furniture", room["furniture"]), ("objects", room["objects"])):
        for i, item in enumerate(items):
            c = item.get("color")
            if c is not None and not (isinstance(c, list) and len(c) == 3 and
                                      all(isinstance(x, int) and 0 <= x <= 255 for x in c)):
                raise RoomError(f"{what}[{i}]: color must be three integers 0..255")
    kinds = {p["kind"] for p in room["planes"]}
    if "floor" not in kinds or "wall" not in kinds:
        raise RoomError("room needs a floor and walls")
    for i, p in enumerate(room["planes"]):
        _check_plane(p, f"planes[{i}]")
        uniq(p["id"], f"planes[{i}]")
    for i, f in enumerate(room["furniture"]):
        uniq(f["id"], f"furniture[{i}]")
        _vec(f["center"], 3, f"furniture[{i}].center")
        _vec(f["size"], 3, f"furniture[{i}].size")
        if min(f["size"]) <= 0.0 or not math.isfinite(f["yaw"]):
            raise RoomError(f"furniture[{i}]: bad size or yaw")
        for j, p in enumerate(f.get("planes", [])):
            _check_plane(p, f"furniture[{i}].planes[{j}]")
            uniq(p["id"], f"furniture[{i}].planes[{j}]")
    if not room["objects"]:
        raise RoomError("room needs at least one object")
    lo, hi = room["bounds"]["min"], room["bounds"]["max"]
    for i, o in enumerate(room["objects"]):
        uniq(o["id"], f"objects[{i}]")
        _vec(o["pose"]["p"], 3, f"objects[{i}].pose.p")
        _vec(o["pose"]["q"], 4, f"objects[{i}].pose.q")
        _vec(o["size"], 3, f"objects[{i}].size")
        if abs(math.sqrt(sum(c * c for c in o["pose"]["q"])) - 1.0) > 1e-6:
            raise RoomError(f"objects[{i}]: orientation is not a unit quaternion")
        if min(o["size"]) <= 0.0 or not isinstance(o.get("grabbable"), bool):
            raise RoomError(f"objects[{i}]: bad size or grabbable flag")
        if any(o["pose"]["p"][k] < lo[k] or o["pose"]["p"][k] > hi[k] for k in range(3)):
            raise RoomError(f"objects[{i}]: outside the room")


def plane_corners(p):
    """Four corners of a plane rectangle (counter-clockwise seen from the normal side)."""
    v = vcross(p["normal"], p["u"])
    hu, hv = p["extent"][0] / 2.0, p["extent"][1] / 2.0
    c = p["center"]
    return [[c[i] + su * hu * p["u"][i] + sv * hv * v[i] for i in range(3)]
            for su, sv in ((-1, -1), (1, -1), (1, 1), (-1, 1))]


def all_planes(room):
    out = list(room["planes"])
    for f in room["furniture"]:
        out.extend(f.get("planes", []))
    return out


def object_by_id(room, oid):
    for o in room["objects"]:
        if o["id"] == oid:
            return o
    raise KeyError(oid)


def furniture_boxes(room):
    """(center, half size, orientation) of every piece of furniture."""
    return [(f["center"], [s / 2.0 for s in f["size"]], q_axis_angle([0.0, 1.0, 0.0], f["yaw"]))
            for f in room["furniture"]]


def point_in_box(point, center, half, q, margin=0.0):
    from .mathx import qrot_inv
    local = qrot_inv(q, vsub(point, center))
    return all(abs(local[i]) <= half[i] + margin for i in range(3))
