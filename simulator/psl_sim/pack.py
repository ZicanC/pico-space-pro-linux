"""Replay pack: the input streams of a recording as fixed-size little-endian records.

Coprocessor back ends (copro-sim, the Vivian model in QEMU) read this file instead of the
JSON Lines streams. Layout: simulator/docs/backend-replay.md; C reader: simulator/backend/psl_replay.h.
"""
import struct

from .recording import BUTTONS, HAND_JOINTS, Recording, RecordingError, SIDES

MAGIC = b"PSLRPLY1"
VERSION = 1
HEADER = struct.Struct("<8sIIIIQQQ32s16s")          # 96 bytes
ENTRY = struct.Struct("<IIQQQ")                      # 32 bytes
STREAM_IDS = {"head": 1, "imu": 2, "gaze": 3, "hands": 4, "controllers": 5, "scenario": 6}
REC_SIZE = {"head": 168, "imu": 56, "gaze": 40, "hands": 8 + 2 * (16 + 56 + HAND_JOINTS * 56),
            "controllers": 8 + 2 * 144, "scenario": 32}
ADVANCE = {"frame": 0, "realtime": 1}
SCENARIO_CODES = {"thermal": 1, "throttle": 2, "ipd": 3, "sleep": 4, "wake": 5}
CTRL_TRACKED, CTRL_CONNECTED = 1, 2
_IDENT = [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0]


def _head(r):
    return struct.pack("<q19dII", r["t"], *r["p"], *r["q"], *r["v"], *r["w"], *r.get("a", (0.0,) * 3),
                       *r.get("dw", (0.0,) * 3), 1 if r.get("tracked", True) else 0, 0)


def _imu(r):
    return struct.pack("<q6d", r["t"], *r["acc"], *r["gyro"])


def _gaze(r):
    return struct.pack("<q3dII", r["t"], *r["dir"], 1 if r["valid"] else 0, 0)


def _hands(r):
    out = [struct.pack("<q", r["t"])]
    for side in SIDES:
        h = r[side]
        if h["tracked"]:
            out.append(struct.pack("<IId7d", 1, 0, h["pinch"], *h["wrist"]["p"], *h["wrist"]["q"]))
            out.append(b"".join(struct.pack("<7d", *j) for j in h["joints"]))
        else:
            out.append(struct.pack("<IId7d", 0, 0, 0.0, *_IDENT))
            out.append(struct.pack("<7d", *_IDENT) * HAND_JOINTS)
    return b"".join(out)


def button_mask(names):
    return sum(1 << BUTTONS.index(n) for n in names)


def _controllers(r):
    out = [struct.pack("<q", r["t"])]
    for side in SIDES:
        c = r[side]
        pose = (*c["p"], *c["q"], *c["v"], *c["w"]) if c["tracked"] else (*_IDENT, *(0.0,) * 6)
        flags = (CTRL_TRACKED if c["tracked"] else 0) | (CTRL_CONNECTED if c.get("connected", True) else 0)
        out.append(struct.pack("<II17d", flags, button_mask(c["buttons"]), *pose,
                               c["trigger"], c["squeeze"], *c["stick"]))
    return b"".join(out)


def _scenario(r):
    if r["type"] not in SCENARIO_CODES:
        raise RecordingError(f"scenario event type {r['type']!r} has no pack code")
    return struct.pack("<qII2d", r["t"], SCENARIO_CODES[r["type"]], 0, float(r.get("value", 0.0)), 0.0)


_ENCODERS = {"head": _head, "imu": _imu, "gaze": _gaze, "hands": _hands, "controllers": _controllers,
             "scenario": _scenario}


def build(recording_dir):
    """Return the bytes of the replay pack of a recording."""
    rec = Recording(recording_dir)
    m = rec.manifest
    if m.get("kind") != "recording":
        raise RecordingError("only recordings (not runs) can be packed")
    names = [n for n in STREAM_IDS if n in m["streams"]]
    blobs = []
    for name in names:
        blob = b"".join(_ENCODERS[name](r) for r in rec.stream(name))
        assert len(blob) == REC_SIZE[name] * len(rec.stream(name)), name
        blobs.append(blob)
    header_size = HEADER.size + ENTRY.size * len(names)
    offset = header_size
    table = []
    for name, blob in zip(names, blobs):
        table.append(ENTRY.pack(STREAM_IDS[name], REC_SIZE[name], len(blob) // REC_SIZE[name], offset, 0))
        offset += len(blob)
    header = HEADER.pack(MAGIC, VERSION, header_size, ADVANCE[m["advance"]], len(names), m["frame_interval_ns"],
                         m["frames"], m["duration_ns"], bytes.fromhex(m["inputs_sha256"]), b"\0" * 16)
    return header + b"".join(table) + b"".join(blobs)


def parse(data):
    """Parse a pack (used by the tests): header fields and the raw record blobs by stream name."""
    magic, version, header_size, advance, n, interval, frames, duration, digest, _ = HEADER.unpack_from(data)
    if magic != MAGIC or version != VERSION:
        raise RecordingError("not a replay pack version 1")
    by_id = {v: k for k, v in STREAM_IDS.items()}
    streams = {}
    for i in range(n):
        sid, size, count, offset, _ = ENTRY.unpack_from(data, HEADER.size + ENTRY.size * i)
        if offset + size * count > len(data):
            raise RecordingError("stream outside the file")
        streams[by_id[sid]] = (size, count, data[offset:offset + size * count])
    return {"advance": advance, "frame_interval_ns": interval, "frames": frames, "duration_ns": duration,
            "inputs_sha256": digest.hex(), "header_size": header_size, "streams": streams}
