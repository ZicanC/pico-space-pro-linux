#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""frame-capture.py - turn a frame-dir (the model's evidence table) into the capture format the
devtools session's display test consumes: "psl-display-capture/1" (devtools/psl/displaytest.py,
devtools/DESIGN.md section 7.2). Field mapping and the known differences: see
docs/b11-frame-interface.md section 11.

  frame-capture.py <frame-dir> [--link bypass|dpu] [--panel-size WxH] [--refresh-hz N]
                               [--path window|lease] [--ap <other frame-dir>] [-o out.json]

What this tool can fill in is only the model's half of a capture:

  model[]  <- the rows with kind=in     (what the model's frame tap received)
  left[]   <- the rows with kind=eyeL   (B13 and later; empty until then)
  right[]  <- the rows with kind=eyeR
  test[]   kind=test rows are reported under "model" as well, flagged with "replay": true
  ap[]     NOT ours. The AP side is what the compositor submitted, which the devtools session
           captures itself (it must stay an independent observation - the "model-disconnected"
           case requires ap[] to pass while model[] fails). --ap <dir> is only for offline
           self-tests of the judge, where both halves come from the same model.
  rpc[]    empty: the RPC sequence arrives with B12 (VstService / XrDisplay).

So a capture produced here alone is deliberately incomplete; it is meant to be merged into the
devtools adapter's result, not to replace it.
"""
import argparse
import csv
import json
import os
import sys

SCHEMA = "psl-display-capture/1"
KIND_TO_LIST = {"in": "model", "eyeL": "left", "eyeR": "right", "test": "model"}
KIND_TO_EYE = {"eyeL": "L", "eyeR": "R"}


def read_rows(frame_dir):
    path = os.path.join(frame_dir, "frames.csv")
    with open(path, newline="") as fh:
        first = fh.readline()
        if not first.startswith("#seq,"):
            sys.exit("%s: not a frame evidence table (header is %r)" % (path, first[:40]))
        names = first.lstrip("#").rstrip("\n").split(",")
        return [dict(zip(names, r)) for r in csv.reader(fh) if r]


def frame_of(row):
    """One capture frame. seq/eye come from the pixels only (frame_no_src must be 'pixel')."""
    no = int(row["frame_no"])
    pixel = row.get("frame_no_src") == "pixel"
    f = {
        "seq": no if (no >= 0 and pixel) else None,
        "eye": KIND_TO_EYE.get(row["kind"]),
        "size": [int(row["width"]), int(row["height"])],
        "t_ns": int(row["vtime_ns"]),
    }
    aux = int(row.get("aux_frame_no", -1))
    if aux >= 0:
        f["aux_seq"] = aux
    if row.get("sha") and row["sha"] != "-":
        f["digest"] = row["sha"]
    if row["kind"] == "test":
        f["replay"] = True
    return f


def capture(frame_dir, link=None, panel_size=None, refresh_hz=None, path=None, ap_dir=None):
    rows = [r for r in read_rows(frame_dir) if r["status"] == "ok"]
    out = {"schema": SCHEMA, "ap": [], "model": [], "left": [], "right": [], "rpc": []}
    for r in rows:
        bucket = KIND_TO_LIST.get(r["kind"])
        if bucket is None:
            continue
        out[bucket].append(frame_of(r))
    if ap_dir:
        out["ap"] = [frame_of(r) for r in read_rows(ap_dir)
                     if r["status"] == "ok" and r["kind"] in ("in", "test")]
    size = None
    for r in rows:
        if r["kind"] in ("in", "test"):
            size = [int(r["width"]), int(r["height"])]
            break
    mode = {"link": link or (rows[0]["mode"] if rows else "unknown")}
    if size:
        mode["size"] = size
    if panel_size:
        mode["panel_size"] = panel_size
    if refresh_hz:
        mode["refresh_hz_nominal"] = refresh_hz
    if path:
        mode["path"] = path
    out["mode"] = mode
    out["source"] = {                      # extra, for the report; the judge ignores unknown keys
        "producer": "stages/stageB/userspace/tools/frame-capture.py",
        "frame_interface_doc": "stages/stageB/docs/b11-frame-interface.md",
        "frame_dir": os.path.abspath(frame_dir),
        "ap_from_model": bool(ap_dir),
        "rows": len(rows),
    }
    return out


def main(argv):
    p = argparse.ArgumentParser(description="frame-dir -> psl-display-capture/1")
    p.add_argument("frame_dir")
    p.add_argument("--link", choices=["bypass", "dpu", "unknown"])
    p.add_argument("--panel-size", help="WxH of one eye panel")
    p.add_argument("--refresh-hz", type=int)
    p.add_argument("--path", choices=["window", "lease"])
    p.add_argument("--ap", dest="ap_dir", help="offline self-tests only; see the module docstring")
    p.add_argument("-o", "--out")
    a = p.parse_args(argv)
    panel = None
    if a.panel_size:
        try:
            panel = [int(x) for x in a.panel_size.lower().split("x")]
            if len(panel) != 2:
                raise ValueError
        except ValueError:
            p.error("--panel-size wants WxH, e.g. 1776x3840")
    cap = capture(a.frame_dir, a.link, panel, a.refresh_hz, a.path, a.ap_dir)
    text = json.dumps(cap, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
    if a.out:
        with open(a.out, "w") as fh:
            fh.write(text)
        print("%s: model=%d left=%d right=%d ap=%d" %
              (a.out, len(cap["model"]), len(cap["left"]), len(cap["right"]), len(cap["ap"])))
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
