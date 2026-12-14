#!/usr/bin/env python3
"""Compare two psl displaytest evidence records (native vs docker runner), aligned by model frame number.

    dtcompare.py EVIDENCE_DIR RUN_A RUN_B [--json OUT]
"""
import collections, csv, gzip, hashlib, json, re, sys
from pathlib import Path

DROP = {"vtime_ns", "vclock_ns", "#seq", "seq"}


def load(ev, run):
    d = Path(ev) / run
    return d, json.loads((d / "record.json").read_text())


def stages_of(rec):
    out = {}
    for c in rec["display"].get("cases", []):
        for s in c.get("stages", []):
            out[(c["name"], s["id"])] = (s.get("status"), s.get("actual"))
    return out


def norm_frames(s):
    return re.sub(r"\d+", "N", s or "")


def frames_csv(p):
    rows = {}
    with open(p, newline="") as f:
        r = csv.DictReader(f)
        for row in r:
            key = (row["kind"], row["frame_no"], row.get("status"))
            rows.setdefault(key, []).append({k: v for k, v in row.items() if k not in DROP and k != "file"})
    return rows


def img_sha(p):
    return hashlib.sha256(gzip.open(p).read()).hexdigest()


def transcript(p):
    lines = []
    for l in p.read_text(errors="replace").splitlines():
        parts = l.split(" ", 1)
        lines.append(parts[1] if len(parts) == 2 and parts[0].isdigit() else l)
    return lines


def main():
    ev, a, b = sys.argv[1:4]
    da, ra = load(ev, a)
    db, rb = load(ev, b)
    rep = {"a": a, "b": b, "backend": ra["mode"]["backend"], "result": (ra["result"], rb["result"]),
           "counts": (ra["counts"], rb["counts"])}
    # 1. verdicts
    sa, sb = stages_of(ra), stages_of(rb)
    rep["stage_keys_equal"] = sorted(sa) == sorted(sb)
    rep["stage_status_equal"] = all(sa[k][0] == sb.get(k, (None,))[0] for k in sa)
    rep["stages_total"] = (len(sa), len(sb))
    rep["stage_keys_only_a"] = ["%s/%s" % k for k in sorted(set(sa) - set(sb))]
    rep["stage_keys_only_b"] = ["%s/%s" % k for k in sorted(set(sb) - set(sa))]
    rep["stage_status_differ"] = ["%s/%s %s->%s" % (k[0], k[1], sa[k][0], sb[k][0]) for k in sorted(set(sa) & set(sb)) if sa[k][0] != sb[k][0]]
    same_actual = [k for k in sa if k in sb and sa[k][1] == sb[k][1]]
    diff_actual = [k for k in sa if k in sb and sa[k][1] != sb[k][1]]
    diff_actual_mod_numbers = [k for k in diff_actual if norm_frames(sa[k][1]) != norm_frames(sb[k][1])]
    rep["actual_identical"] = len(same_actual)
    rep["actual_differ_only_numbers"] = len(diff_actual) - len(diff_actual_mod_numbers)
    rep["actual_differ_other"] = [{"case": k[0], "stage": k[1], "a": sa[k][1], "b": sb[k][1]} for k in diff_actual_mod_numbers]
    rep["steps"] = [(x["name"], x["status"], y["status"]) for x, y in zip(ra["steps"], rb["steps"])]
    rep["steps_equal"] = [(x["name"], x["status"]) for x in ra["steps"]] == [(y["name"], y["status"]) for y in rb["steps"]]
    # 2. frames.csv, aligned by (kind, frame_no)
    fc = {}
    for pa in sorted(da.glob("*-frames.csv")):
        pb = db / pa.name
        if not pb.is_file():
            fc[pa.name] = "only in A"
            continue
        A, B = frames_csv(pa), frames_csv(pb)
        common = sorted(set(A) & set(B), key=lambda k: (k[0], int(k[1]) if k[1].lstrip("-").isdigit() else 0))
        eq = [k for k in common if A[k] == B[k]]
        ne = [k for k in common if A[k] != B[k]]
        sha_ne = [k for k in ne if [r.get("sha") for r in A[k]] != [r.get("sha") for r in B[k]]]
        fA = sorted({int(k[1]) for k in A if k[0] == "in" and k[1].lstrip("-").isdigit()})
        fB = sorted({int(k[1]) for k in B if k[0] == "in" and k[1].lstrip("-").isdigit()})
        fc[pa.name] = {"rows_a": sum(len(v) for v in A.values()), "rows_b": sum(len(v) for v in B.values()),
                       "common_keys": len(common), "identical": len(eq), "differ": len(ne), "sha_differ": len(sha_ne),
                       "differ_keys": ["%s:%s" % (k[0], k[1]) for k in ne],
                       "differ_fields": sorted({f for k in ne for ra_, rb_ in zip(A[k], B[k]) for f in ra_ if ra_.get(f) != rb_.get(f)}),
                       "in_frames_a": (fA[0], fA[-1], len(fA)) if fA else None,
                       "in_frames_b": (fB[0], fB[-1], len(fB)) if fB else None}
    rep["frames_csv"] = fc
    # which case's capture segment each differing frame belongs to, in each run
    def segs(d):
        out = {}
        for c in sorted(d.glob("capture-*.json")):
            try:
                j = json.loads(c.read_text())
            except Exception:
                continue
            fr = set()
            for side in ("left", "right", "model"):
                for e in j.get(side) or []:
                    n = e.get("seq") if e.get("seq") is not None else None
                    m = re.search(r"f(\d+)\.ppm", e.get("file") or "")
                    if m:
                        fr.add(int(m.group(1)))
            out[c.stem[8:]] = (min(fr), max(fr)) if fr else None
        return out
    rep["segments"] = {"a": segs(da), "b": segs(db)}
    # 3. images: same name -> decompressed bytes; frame-number-only differences listed
    ia = {p.name: p for p in da.glob("*.ppm.gz")}
    ib = {p.name: p for p in db.glob("*.ppm.gz")}
    same_name = sorted(set(ia) & set(ib))
    rep["images_same_name"] = len(same_name)
    rep["images_same_name_identical"] = sum(img_sha(ia[n]) == img_sha(ib[n]) for n in same_name)
    rep["images_same_name_differ"] = [n for n in same_name if img_sha(ia[n]) != img_sha(ib[n])]
    rep["images_only_a"] = sorted(set(ia) - set(ib))
    rep["images_only_b"] = sorted(set(ib) - set(ia))
    # images with different frame numbers: check against the other run's frames.csv sha for that frame
    # (the model hashes each frame it took; the image's pixels should match the other run's frame of the same number)
    # 4. transcripts, without the record sequence number
    tr = {}
    for pa in sorted(da.glob("*-transcript-display.txt")):
        pb = db / pa.name
        if not pb.is_file():
            tr[pa.name] = "only in A"
            continue
        A, B = transcript(pa), transcript(pb)
        ca, cb = collections.Counter(A), collections.Counter(B)
        tr[pa.name] = {"lines_a": len(A), "lines_b": len(B), "identical_sequence": A == B,
                       "only_a": list((ca - cb).elements())[:6], "only_b": list((cb - ca).elements())[:6],
                       "n_only_a": sum((ca - cb).values()), "n_only_b": sum((cb - ca).values())}
    rep["transcripts"] = tr
    mk = {}
    for pa in sorted(da.glob("*-frame-mark.log")):
        pb = db / pa.name
        if pb.is_file():
            A, B = pa.read_text(errors="replace").splitlines(), pb.read_text(errors="replace").splitlines()
            mk[pa.name] = {"lines_a": len(A), "lines_b": len(B), "identical": A == B,
                           "identical_mod_numbers": [norm_frames(x) for x in A] == [norm_frames(x) for x in B]}
    rep["frame_mark_logs"] = mk
    out = json.dumps(rep, ensure_ascii=False, indent=1)
    if "--json" in sys.argv:
        Path(sys.argv[sys.argv.index("--json") + 1]).write_text(out)
    print(out)


if __name__ == "__main__":
    main()
