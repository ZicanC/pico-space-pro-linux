"""Compare replay runs with each other and with the recording they replayed."""
from .mathx import q_angle, v_angle, vnorm, vsub
from .recording import Recording, SIDES



class Report:
    def __init__(self):
        self.lines = []
        self.failures = 0

    def ok(self, text):
        self.lines.append("ok    " + text)

    def fail(self, text):
        self.failures += 1
        self.lines.append("FAIL  " + text)

    def note(self, text):
        self.lines.append("      " + text)

    @property
    def passed(self):
        return self.failures == 0


def _first_difference(a, b):
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            keys = sorted(k for k in set(x) | set(y) if x.get(k) != y.get(k)) if isinstance(x, dict) else []
            return i, keys
    return min(len(a), len(b)), ["(length)"]


def compare_runs(dir_a, dir_b, report=None):
    """Frame-stepped rule: both runs replayed the same inputs and every output record is identical."""
    rep = report or Report()
    a, b = Recording(dir_a), Recording(dir_b)
    ma, mb = a.manifest, b.manifest
    for m, d in ((ma, dir_a), (mb, dir_b)):
        if m.get("kind") != "run":
            rep.fail(f"{d}: not a replay run")
    if not rep.passed:
        return rep
    ia, ib = ma["replayed"]["inputs_sha256"], mb["replayed"]["inputs_sha256"]
    if ia != ib:
        rep.fail(f"the runs replayed different inputs ({ia[:12]} / {ib[:12]})")
    else:
        rep.ok(f"both runs replayed inputs {ia[:12]}")
    if ma["room"]["sha256"] != mb["room"]["sha256"]:
        rep.fail("the runs used different room files")
    if ma["advance"] != mb["advance"] or ma["frame_interval_ns"] != mb["frame_interval_ns"]:
        rep.fail("the runs advanced time differently")
    if ma["advance"] != "frame":
        rep.fail("record-for-record comparison needs frame-stepped runs (use the tolerance check)")
        return rep
    for name in sorted(set(ma["streams"]) | set(mb["streams"])):
        if name not in ma["streams"] or name not in mb["streams"]:
            rep.fail(f"{name}: only in one run")
            continue
        ea, eb = ma["streams"][name], mb["streams"][name]
        if ea["sha256"] == eb["sha256"]:
            rep.ok(f"{name}: {ea['count']} records identical")
            continue
        i, keys = _first_difference(a.stream(name), b.stream(name))
        rep.fail(f"{name}: differs at record {i} ({', '.join(keys)}); {ea['count']} / {eb['count']} records")
        ra = a.stream(name)[i] if i < ea["count"] else None
        rb = b.stream(name)[i] if i < eb["count"] else None
        rep.note(f"a: {_brief(ra)}")
        rep.note(f"b: {_brief(rb)}")
    return rep


def _brief(r):
    if r is None:
        return "(no record)"
    keep = {k: r[k] for k in ("t", "frame", "type", "object", "by") if k in r}
    return str(keep) if keep else str(r)[:160]


def compare_inputs(dir_a, dir_b, report=None):
    rep = report or Report()
    a, b = Recording(dir_a), Recording(dir_b)
    for name in sorted(set(a.streams) | set(b.streams)):
        ea, eb = a.streams.get(name), b.streams.get(name)
        if ea is None or eb is None or ea["role"] != "input":
            continue
        if ea["sha256"] == eb["sha256"]:
            rep.ok(f"{name}: {ea['count']} input records identical")
        else:
            i, keys = _first_difference(a.stream(name), b.stream(name))
            rep.fail(f"{name}: inputs differ at record {i} ({', '.join(keys)})")
    return rep


class _Max:
    def __init__(self):
        self.value = 0.0
        self.where = None
        self.count = 0

    def add(self, v, where):
        self.count += 1
        if v > self.value or self.where is None:
            self.value, self.where = v, where


def _event_key(e):
    return (e["frame"], e["type"], e.get("object"), e.get("by"))


def check_against_recording(rec_dir, run_dir, *, pos_tol=1e-4, ang_tol=1e-4, value_tol=1e-5, report=None):
    """What a replay made visible against what the recording says it should (expect.py).

    The observed values went through the coprocessor queue formats (float32 in several places)
    and the runtime, so values are compared with tolerances: positions in metres, angles in
    radians. Flags, buttons, event order and frame numbers must match exactly.
    """
    from . import expect
    rep = report or Report()
    rec, run = Recording(rec_dir), Recording(run_dir)
    if run.manifest["replayed"]["inputs_sha256"] != rec.manifest["inputs_sha256"]:
        rep.fail("the run did not replay this recording")
        return rep
    streams = {name: rec.stream(name) for name in ("head", "imu", "gaze", "hands", "controllers")}
    scenario = rec.stream("scenario") if "scenario" in rec.streams else []
    interval = rec.manifest["frame_interval_ns"]
    states = expect.frame_states(rec.manifest["frames"], interval, scenario)
    want = list(expect.observations(streams, states))

    def obs(name):
        if name not in run.streams:
            rep.fail(f"{name}: missing in the run")
            return []
        records = run.stream(name)
        if len(records) != len(want):
            rep.fail(f"{name}: {len(records)} frames observed, recording has {len(want)}")
            return []
        for o, (st, *_) in zip(records, want):
            if o["frame"] != st.frame or o["t"] != st.t:
                rep.fail(f"{name}: record of frame {o['frame']} at t={o['t']}, expected frame {st.frame} at t={st.t}")
                return []
        return records

    def verdict(what, m, tol, unit):
        if m.count == 0:
            rep.note(f"{what}: nothing to compare")
        elif m.value <= tol:
            rep.ok(f"{what}: max error {m.value:.3g} {unit} over {m.count} values (tolerance {tol:g})")
        else:
            rep.fail(f"{what}: max error {m.value:.3g} {unit} at frame {m.where} (tolerance {tol:g})")

    def flags(what, mism, total):
        if mism:
            rep.fail(f"{what}: differs in {len(mism)} places, first at frame {mism[0]}")
        elif total:
            rep.ok(f"{what}: identical in {total} places")

    pos, ang, mism = _Max(), _Max(), []
    records = obs("obs_head")
    for o, (st, head, *_) in zip(records, want):
        if o["valid"] != head.get("tracked", True):
            mism.append(st.frame)
        elif o["valid"]:
            pos.add(vnorm(vsub(o["p"], head["p"])), st.frame)
            ang.add(q_angle(o["q"], head["q"]), st.frame)
    verdict("head position", pos, pos_tol, "m")
    verdict("head orientation", ang, ang_tol, "rad")
    flags("head tracked flag", mism, len(records))

    ang, mism = _Max(), []
    records = obs("obs_gaze")
    for o, (st, _, gaze, *_) in zip(records, want):
        if o["valid"] != gaze["valid"]:
            mism.append(st.frame)
        elif o["valid"]:
            ang.add(v_angle(o["dir"], gaze["dir"]), st.frame)
    verdict("gaze direction", ang, ang_tol, "rad")
    flags("gaze valid flag", mism, len(records))

    pos, mism = _Max(), []
    records = obs("obs_hands")
    for o, (st, _, _, hands, _) in zip(records, want):
        for side in SIDES:
            if o[side]["tracked"] != hands[side]["tracked"]:
                mism.append(st.frame)
            elif o[side]["tracked"]:
                for jo, jt in zip(o[side]["joints"], hands[side]["joints"]):
                    pos.add(vnorm(vsub(jo[:3], jt[:3])), st.frame)
    verdict("hand joint positions", pos, pos_tol, "m")
    flags("hand tracked flags", mism, 2 * len(records))

    pos, ang, val, mism, btn = _Max(), _Max(), _Max(), [], []
    records = obs("obs_controllers")
    for o, (st, _, _, _, ctrls) in zip(records, want):
        for side in SIDES:
            co, ct = o[side], ctrls[side]
            if co["tracked"] != ct["tracked"]:
                mism.append(st.frame)
            elif co["tracked"]:
                pos.add(vnorm(vsub(co["p"], ct["p"])), st.frame)
                ang.add(q_angle(co["q"], ct["q"]), st.frame)
            if sorted(co["buttons"]) != sorted(ct["buttons"]):
                btn.append(st.frame)
            for k in ("trigger", "squeeze"):
                val.add(abs(co[k] - ct[k]), st.frame)
            for i in range(2):
                val.add(abs(co["stick"][i] - ct["stick"][i]), st.frame)
    verdict("controller position", pos, pos_tol, "m")
    verdict("controller orientation", ang, ang_tol, "rad")
    verdict("controller analog inputs", val, value_tol, "")
    flags("controller tracked flags", mism, 2 * len(records))
    flags("controller buttons", btn, 2 * len(records))

    if "obs_views" in run.streams:
        ipd, n = _Max(), 0
        records = obs("obs_views")
        for o, (st, *_) in zip(records, want):
            if st.ipd_mm is not None and o["valid"]:
                n += 1
                ipd.add(abs(o["ipd"] - min(expect.IPD_MAX_MM, max(expect.IPD_MIN_MM, st.ipd_mm)) / 1000.0), st.frame)
        if n:
            verdict("interpupillary distance", ipd, 1e-6, "m")

    if "drv_imu" in run.streams:
        want_imu = expect.expected_imu(streams, states, interval)
        got = run.stream("drv_imu")
        worst, temp = _Max(), _Max()
        bad = None
        for k, (g, w) in enumerate(zip(got, want_imu)):
            if g["t"] != w[0] or g["kind"] != w[1] or g["index"] != w[4]:
                bad = k
                break
            worst.add(max(abs(g["v"][i] - w[2][i]) for i in range(3)), k)
            temp.add(abs(g["temp"] - w[3]), k)
        if len(got) != len(want_imu):
            rep.fail(f"sensor events: driver read {len(got)}, the recording has {len(want_imu)}")
        elif bad is not None:
            rep.fail(f"sensor events: event {bad} is {got[bad]['kind']} t={got[bad]['t']} index={got[bad]['index']}, "
                     f"expected {want_imu[bad][1]} t={want_imu[bad][0]} index={want_imu[bad][4]}")
        else:
            rep.ok(f"sensor events: {len(got)} accelerometer / gyroscope events in the recorded order")
            verdict("sensor values", worst, 1e-5, "(m/s^2, rad/s)")
            verdict("sensor temperature", temp, 1e-4, "degC")

    if "expect_events" in rec.streams and "events" in run.streams:
        want_ev = [_event_key(e) for e in rec.stream("expect_events")]
        got_ev = [_event_key(e) for e in run.stream("events")]
        if want_ev == got_ev:
            rep.ok(f"events: {len(got_ev)} events match the expected ones (frame, type, object, effector)")
            worst, value = _Max(), _Max()
            for e, x in zip(run.stream("events"), rec.stream("expect_events")):
                if e["type"] == "release":
                    worst.add(vnorm(vsub(e["p"], x["p"])), e["frame"])
                if "value" in x:
                    value.add(abs(e.get("value", float("inf")) - x["value"]), e["frame"])
            if worst.count:
                verdict("released object position", worst, pos_tol, "m")
            if value.count:
                verdict("event values", value, 1e-9, "")
        else:
            i = next((k for k, (x, y) in enumerate(zip(want_ev, got_ev)) if x != y), min(len(want_ev), len(got_ev)))
            rep.fail(f"events: differ from the expected ones at event {i}: expected "
                     f"{want_ev[i] if i < len(want_ev) else None}, got {got_ev[i] if i < len(got_ev) else None}")
    else:
        rep.fail("events: expect_events or events stream missing")
    return rep


def check_realtime(rec_dir, run_dir, *, head_pos=0.03, head_ang=0.06, ctrl_pos=0.03, ctrl_ang=0.06, hand_pos=0.10,
                   gaze_ang=0.15, min_frames=100, stall_ms=100.0, max_stalled=0.02, report=None):
    """A realtime replay against the trajectory itself.

    Simulation time follows the clock here, so no two runs are the same record for record.
    Each observed sample is compared with the true value of the scenario at the sample's own
    simulation time, within the tolerances given (metres, radians); the events must have the
    same type, object and effector in the same order as the expected ones.

    Where the tolerances come from: head and controller poses are predicted by the driver, so
    they are normally right to a fraction of a millimetre; the tolerance leaves room for one
    host stall of about 50 ms during fast motion. Hand joints and gaze are not predicted (the
    driver returns the latest sample), so they lag by up to one sample interval plus the
    stall: a hand moving at 2 m/s is then up to 10 cm behind.

    A frame during which the host stood still for longer than stall_ms (the next frame starts
    that much later) is left out of the value checks: its poses were read at very different
    moments, which says nothing about the replay. Such frames are counted, and more than
    max_stalled of all frames fails the check.
    """
    from . import world as world_mod
    rep = report or Report()
    rec, run = Recording(rec_dir), Recording(run_dir)
    if run.manifest["replayed"]["inputs_sha256"] != rec.manifest["inputs_sha256"]:
        rep.fail("the run did not replay this recording")
        return rep
    if run.manifest["advance"] != "realtime":
        rep.fail("not a realtime run (use check / compare for frame-stepped runs)")
        return rep
    if "scenario" in rec.streams:
        rep.fail("recordings with scheduled events have no realtime check yet")
        return rep
    w = world_mod.World(rec.room(), rec.manifest["scenario"])
    duration = rec.manifest["duration_ns"]

    def truth(t_ns):
        t = t_ns * 1e-9
        head, (yaw, dyaw) = w.head(t)
        return head, yaw, dyaw, t

    def verdict(what, m, tol, unit):
        if m.count == 0:
            rep.fail(f"{what}: nothing to compare")
        elif m.value <= tol:
            rep.ok(f"{what}: max error {m.value:.3g} {unit} over {m.count} samples (tolerance {tol:g})")
        else:
            rep.fail(f"{what}: max error {m.value:.3g} {unit} at frame {m.where} (tolerance {tol:g})")

    heads = run.stream("obs_head")
    span = (heads[-1]["t"] - heads[0]["t"]) * 1e-9 if heads else 0.0
    if len(heads) < min_frames or heads[-1]["t"] < 0.9 * duration:
        rep.fail(f"the run covers {len(heads)} frames up to t={heads[-1]['t'] * 1e-9 if heads else 0:.2f} s "
                 f"of {duration * 1e-9:.2f} s")
    else:
        rep.ok(f"{len(heads)} frames over {span:.2f} s ({len(heads) / span:.0f} per second)")
    stalled = {a["frame"] for a, b in zip(heads, heads[1:]) if (b["t"] - a["t"]) * 1e-6 > stall_ms}
    if stalled:
        longest = max((b["t"] - a["t"]) * 1e-6 for a, b in zip(heads, heads[1:]))
        text = (f"{len(stalled)} frames left out: the host stalled for more than {stall_ms:g} ms during them "
                f"(longest {longest:.0f} ms)")
        if len(stalled) > max_stalled * len(heads):
            rep.fail(text + f"; that is more than {max_stalled:.0%} of the run")
        else:
            rep.note(text)

    pos, ang, lost = _Max(), _Max(), 0
    for o in heads:
        head, *_ = truth(o["t"])
        if o["frame"] in stalled:
            continue
        if not o["valid"]:
            lost += 1
            continue
        pos.add(vnorm(vsub(o["p"], head["p"])), o["frame"])
        ang.add(q_angle(o["q"], head["q"]), o["frame"])
    verdict("head position", pos, head_pos, "m")
    verdict("head orientation", ang, head_ang, "rad")
    if lost > len(heads) // 20:
        rep.fail(f"head: {lost} of {len(heads)} frames without a tracked pose")
    elif lost:
        rep.note(f"head: {lost} frames at the start before the first pose arrived")

    ang = _Max()
    for o in run.stream("obs_gaze"):
        if o["frame"] in stalled:
            continue
        head, *_ = truth(o["t"])
        g = w.gaze(o["t"] * 1e-9, head)
        if o["valid"] and g["valid"]:
            ang.add(v_angle(o["dir"], g["dir"]), o["frame"])
    verdict("gaze direction", ang, gaze_ang, "rad")

    pos = _Max()
    for o in run.stream("obs_hands"):
        if o["frame"] in stalled:
            continue
        head, yaw, dyaw, t = truth(o["t"])
        for side in SIDES:
            if o[side]["tracked"]:
                h = w.hand(side, t, head, yaw, dyaw)
                if h["tracked"]:
                    for j in (0, 1, 5, 10, 25):         # palm, wrist, thumb tip, index tip, little tip
                        pos.add(vnorm(vsub(o[side]["joints"][j][:3], h["joints"][j][:3])), o["frame"])
    verdict("hand joint positions", pos, hand_pos, "m")

    pos, ang = _Max(), _Max()
    for o in run.stream("obs_controllers"):
        if o["frame"] in stalled:
            continue
        head, yaw, dyaw, t = truth(o["t"])
        for side in SIDES:
            if o[side]["tracked"]:
                c = w.controller(side, t, head, yaw, dyaw)
                if c["tracked"]:
                    pos.add(vnorm(vsub(o[side]["p"], c["p"])), o["frame"])
                    ang.add(q_angle(o[side]["q"], c["q"]), o["frame"])
    verdict("controller position", pos, ctrl_pos, "m")
    verdict("controller orientation", ang, ctrl_ang, "rad")

    def keys(events):
        return [(e["type"], e.get("object"), e.get("by")) for e in events]

    # The first frames of a realtime run come before any data has arrived: devices appear
    # one after the other, which shows up as tracking_found events the recording does not have.
    got = keys(run.stream("events"))
    want = keys(rec.stream("expect_events"))
    startup = 0
    while startup < len(got) and got[startup][0] == "tracking_found" and (startup >= len(want) or
                                                                         got[startup] != want[startup]):
        startup += 1
    got = got[startup:]
    if got == want:
        rep.ok(f"events: {len(got)} events of the expected type, object and effector in the expected order"
               + (f" (after {startup} start-up tracking_found events)" if startup else ""))
    else:
        i = next((k for k, (x, y) in enumerate(zip(want, got)) if x != y), min(len(want), len(got)))
        rep.fail(f"events: differ from the expected ones at event {i}: expected "
                 f"{want[i] if i < len(want) else None}, got {got[i] if i < len(got) else None}")
        # What the run looked like around that event, so that the cause can be told from the
        # report: how far apart the application's frames were, and how old the gaze sample was
        # that the application got (the delay at which the true gaze fits the observed one best).
        # This does not change the verdict.
        events = run.stream("events")
        if startup + i < len(events):
            f0 = events[startup + i]["frame"]
            by_frame = {o["frame"]: o for o in heads}
            gaze = {o["frame"]: o for o in run.stream("obs_gaze")}
            near = [f for f in range(f0 - 4, f0 + 2) if f in by_frame and f + 1 in by_frame]
            gaps = ", ".join(f"{(by_frame[f + 1]['t'] - by_frame[f]['t']) * 1e-6:.1f}" for f in near)
            lags = []
            for f in near:
                o = gaze.get(f)
                if not o or not o["valid"]:
                    continue
                best = None
                for tau_ms in range(0, 121, 2):
                    tt = max(0, o["t"] - tau_ms * 1000000)
                    g = w.gaze(tt * 1e-9, truth(tt)[0])
                    if g["valid"]:
                        e = v_angle(o["dir"], g["dir"])
                        if best is None or e < best[0]:
                            best = (e, tau_ms)
                if best:
                    lags.append(f"{best[1]}")
            rep.note(f"that event is in frame {f0} of the run (t = {events[startup + i]['t'] * 1e-9:.3f} s); frame intervals "
                     f"around it: {gaps} ms; age of the gaze sample in those frames: {', '.join(lags) or 'n/a'} ms "
                     f"(samples come every {rec.manifest['frame_interval_ns'] * 1e-6:.1f} ms)")
    return rep


def check_render(rec_dir, run_dir, *, sample=8, min_match=0.99, report=None):
    """The eye images a rendering run submitted against the reference renderer.

    For every image the run saved (shots/shot-<frame>-L|R.ppm) the view is the one the
    application recorded for that frame (obs_views: pose in the room, field of view), the
    scene is the room with every object where the recording puts it in that frame, and the
    gazed / held state the recording expects. Checked: a grid of sampled pixels equals the
    reference (psl_sim.render_ref); every object whose centre is visible has the expected
    colour there; a gazed object shows its white frame, other objects show none; a held
    object is in its complementary colour.
    """
    import os
    import re
    from . import camera, render_ref
    rep = report or Report()
    rec, run = Recording(rec_dir), Recording(run_dir)
    if run.manifest["replayed"]["inputs_sha256"] != rec.manifest["inputs_sha256"]:
        rep.fail("the run did not replay this recording")
        return rep
    if run.manifest["advance"] != "frame":
        rep.fail("the image check needs a frame-stepped run")
        return rep
    shots_dir = os.path.join(run_dir, "shots")
    names = sorted(n for n in (os.listdir(shots_dir) if os.path.isdir(shots_dir) else [])
                   if re.fullmatch(r"shot-\d{6}-[LR]\.ppm", n))
    if not names:
        rep.fail("the run saved no eye images (psl-room-app --render --shot-every N)")
        return rep
    tracks = camera.object_tracks(rec)
    views = run.stream("obs_views")
    room = rec.room()
    scene = render_ref.Scene(room)
    white = {(255, 255, 255), (199, 199, 199), (159, 159, 159), (111, 111, 111)}
    sampled = matched = 0
    seen = {"normal": 0, "gazed": 0, "held": 0}
    worst = None
    problems = []
    for name in names:
        frame, eye = int(name[5:11]), "left" if name[12] == "L" else "right"
        if frame > len(views) or not views[frame - 1]["valid"]:
            continue
        v = views[frame - 1][eye]
        img = camera.read_ppm(os.path.join(shots_dir, name))
        w, h = img[0], img[1]
        view = render_ref.View.from_fov(v["sp"], v["sq"], v["fov"], w, h)
        tr = tracks[frame - 1]
        scene.place(tr["poses"], tr["gaze"], tr["held"])
        good = total = 0
        for j in range(sample // 2, h, sample):
            for i in range(sample // 2, w, sample):
                total += 1
                good += camera.pixel(img, i, j) == render_ref.pixel(scene, view, i, j)[0]
        sampled += total
        matched += good
        if worst is None or good / total < worst[0]:
            worst = (good / total, name)
        for o in room["objects"]:
            b = scene.objects[o["id"]]
            xy = view.project(b["center"])
            if xy is None or not (2 <= xy[0] < w - 2 and 2 <= xy[1] < h - 2):
                continue
            ci, cj = int(xy[0]), int(xy[1])
            want, what = render_ref.pixel(scene, view, ci, cj)
            if what != o["id"]:
                continue                        # something is in front of its centre
            state = ("normal", "gazed", "held")[b["state"]]
            seen[state] += 1
            got = camera.pixel(img, ci, cj)
            if got != want:
                problems.append(f"{name}: {o['id']} ({state}) centre pixel ({ci}, {cj}) is {got}, expected {want}")
                continue
            if b["state"] == render_ref.HELD:
                plain = {tuple(render_ref.shade(b["color"], k)) for k in (256, 200, 160, 112)}
                if tuple(got) in plain:
                    problems.append(f"{name}: held {o['id']} is drawn in its ordinary colour")
            # The white frame: pixels of this object that are a shade of pure white.
            r = max(b["half"]) * 2.5
            corners = [view.project([b["center"][0] + sx * r, b["center"][1] + sy * r, b["center"][2] + sz * r])
                       for sx in (-1, 1) for sy in (-1, 1) for sz in (-1, 1)]
            if any(c is None for c in corners):
                continue
            x0, x1 = max(0, int(min(c[0] for c in corners))), min(w - 1, int(max(c[0] for c in corners)))
            y0, y1 = max(0, int(min(c[1] for c in corners))), min(h - 1, int(max(c[1] for c in corners)))
            frame_px = sum(1 for j in range(y0, y1 + 1) for i in range(x0, x1 + 1)
                           if tuple(camera.pixel(img, i, j)) in white
                           and render_ref.pixel(scene, view, i, j)[1] == o["id"])
            if b["state"] == render_ref.GAZED and frame_px == 0:
                problems.append(f"{name}: gazed {o['id']} shows no white frame")
            if b["state"] != render_ref.GAZED and frame_px:
                problems.append(f"{name}: {o['id']} ({state}) shows {frame_px} white frame pixels")
    if sampled == 0:
        rep.fail("no image could be checked")
        return rep
    ratio = matched / sampled
    text = (f"{len(names)} eye images, {sampled} sampled pixels: {ratio:.2%} equal the reference "
            f"(worst image {worst[1]} {worst[0]:.2%}, required {min_match:.0%})")
    (rep.ok if ratio >= min_match and worst[0] >= min_match - 0.04 else rep.fail)(text)
    for p in problems[:10]:
        rep.fail(p)
    if not problems:
        rep.ok(f"objects seen at their projected place with the expected look: {seen['normal']} plain, "
               f"{seen['gazed']} gazed (white frame), {seen['held']} held (complementary colour)")
    if seen["gazed"] == 0 or seen["held"] == 0:
        rep.fail("the saved images show no gazed or no held object, so that feedback was not checked")
    return rep
