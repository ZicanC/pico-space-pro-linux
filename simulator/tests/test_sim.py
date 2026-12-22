"""Unit tests for the simulator's Python side (no OpenXR runtime needed).

Run from simulator/: python3 -m unittest discover -s tests
"""
import copy
import json
import math
import os
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from psl_sim import (FRAME_INTERVAL_NS, camera, compare, drive, expect, interact, pack, recording, render_ref,  # noqa: E402
                     room, screen, world)
from psl_sim.mathx import (q_angle, q_axis_angle, q_yaw_pitch, qmul, qconj, qrot, qrot_inv,  # noqa: E402
                           v_angle, vadd, vnorm, vscale, vsub)

SCENARIOS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scenarios")


def load_scenario(name="walk-look-grab"):
    with open(os.path.join(SCENARIOS, name + ".json"), encoding="utf-8") as f:
        return json.load(f)


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.room_path = os.path.join(cls.tmp.name, "room.json")
        room.write(room.build_room(), cls.room_path)
        cls.rec = os.path.join(cls.tmp.name, "rec")
        cls.manifest = world.generate(cls.room_path, load_scenario(), cls.rec)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()


class RoomTest(Base):
    def test_room_is_valid_and_reproducible(self):
        r = room.load(self.room_path)
        self.assertEqual(room.dumps(r), room.dumps(room.build_room()))
        self.assertEqual({p["kind"] for p in r["planes"]}, {"floor", "ceiling", "wall"})
        self.assertGreaterEqual(len(r["furniture"]), 3)
        self.assertGreaterEqual(len([o for o in r["objects"] if o["grabbable"]]), 3)

    def test_real_dimensions(self):
        r = room.load(self.room_path)
        lo, hi = r["bounds"]["min"], r["bounds"]["max"]
        self.assertEqual([hi[i] - lo[i] for i in range(3)], [5.0, 2.6, 4.0])
        for p in room.all_planes(r):
            for c in room.plane_corners(p):
                for i in range(3):
                    self.assertGreaterEqual(c[i], lo[i] - 1e-9)
                    self.assertLessEqual(c[i], hi[i] + 1e-9)

    def test_objects_rest_on_their_support(self):
        r = room.load(self.room_path)
        tops = {f["id"]: f["center"][1] + f["size"][1] / 2 for f in r["furniture"]}
        for o in r["objects"]:
            self.assertAlmostEqual(o["pose"]["p"][1] - o["size"][1] / 2, tops[o["support"]], places=9)

    def test_bad_rooms_are_rejected(self):
        for mutate in (lambda r: r.update(units="cm"),
                       lambda r: r["objects"][0]["pose"]["q"].__setitem__(3, 2.0),
                       lambda r: r["objects"][0]["pose"]["p"].__setitem__(0, 99.0),
                       lambda r: r["planes"][0]["normal"].__setitem__(1, 0.5),
                       lambda r: r["objects"].append(copy.deepcopy(r["objects"][0])),
                       lambda r: r.update(objects=[])):
            r = room.build_room()
            mutate(r)
            with self.assertRaises(room.RoomError):
                room.validate(r)


class RecordingTest(Base):
    def test_valid(self):
        self.assertEqual(recording.validate(self.rec), [])
        m = self.manifest
        self.assertEqual(m["frame_interval_ns"], FRAME_INTERVAL_NS[72])
        self.assertEqual(m["streams"]["head"]["count"], m["frames"])
        self.assertEqual(m["duration_ns"], (m["frames"] - 1) * m["frame_interval_ns"])

    def test_generation_is_reproducible(self):
        again = os.path.join(self.tmp.name, "again")
        m = world.generate(self.room_path, load_scenario(), again)
        self.assertEqual(m["inputs_sha256"], self.manifest["inputs_sha256"])
        self.assertEqual(m["streams"], self.manifest["streams"])

    def test_tampering_is_detected(self):
        bad = os.path.join(self.tmp.name, "bad")
        world.generate(self.room_path, load_scenario(), bad)
        with open(os.path.join(bad, "gaze.jsonl"), "a") as f:
            f.write('{"t":1,"dir":[0,0,-1],"valid":true}\n')
        self.assertTrue(any("digest" in p for p in recording.validate(bad)))
        world.generate(self.room_path, load_scenario(), bad)
        with open(os.path.join(bad, "room.json"), "a") as f:
            f.write(" ")
        self.assertTrue(any("room" in p for p in recording.validate(bad)))

    def test_bad_records_are_reported(self):
        cases = {
            "head": {"t": 0, "p": [0, 0, 0], "q": [0, 0, 0, 2], "v": [0, 0, 0], "w": [0, 0, 0]},
            "imu": {"t": 0, "acc": [0, 0], "gyro": [0, 0, 0]},
            "gaze": {"t": 0, "dir": [0, 0, -2], "valid": True},
        }
        for name, rec in cases.items():
            d = os.path.join(self.tmp.name, "bad-" + name)
            rec0 = recording.Recording(self.rec)
            streams = {n: rec0.stream(n) for n in rec0.streams}
            streams[name] = [rec]
            m = rec0.manifest
            recording.write(d, self.room_path, streams, frame_interval_ns=m["frame_interval_ns"],
                            frames=m["frames"], duration_ns=m["duration_ns"])
            self.assertTrue(any(p.startswith(name + "[0]") for p in recording.validate(d)), name)

    def test_time_must_not_go_backwards(self):
        d = os.path.join(self.tmp.name, "backwards")
        rec0 = recording.Recording(self.rec)
        streams = {n: list(rec0.stream(n)) for n in rec0.streams}
        streams["imu"][5], streams["imu"][6] = streams["imu"][6], streams["imu"][5]
        m = rec0.manifest
        recording.write(d, self.room_path, streams, frame_interval_ns=m["frame_interval_ns"], frames=m["frames"],
                        duration_ns=m["duration_ns"])
        self.assertTrue(any("backwards" in p for p in recording.validate(d)))


class WorldTest(Base):
    def setUp(self):
        self.world = world.World(room.load(self.room_path), load_scenario())

    def test_derivatives_are_analytic(self):
        """Velocity, acceleration and angular velocity agree with central differences."""
        w, h = self.world, 1e-4
        worst_v = worst_a = worst_w = worst_dw = 0.0
        t = 0.05
        while t < w.end - 0.05:
            a, _ = w.head(t)
            lo, _ = w.head(t - h)
            hi, _ = w.head(t + h)
            worst_v = max(worst_v, vnorm(vsub(a["v"], vscale(vsub(hi["p"], lo["p"]), 1 / (2 * h)))))
            worst_a = max(worst_a, vnorm(vsub(a["a"], vscale(vsub(hi["v"], lo["v"]), 1 / (2 * h)))))
            dq = qmul(hi["q"], qconj(lo["q"]))          # rotation over 2h, room frame
            num_w = vscale(dq[:3], 2.0 / (2 * h))
            worst_w = max(worst_w, vnorm(vsub(a["w"], num_w)))
            worst_dw = max(worst_dw, vnorm(vsub(a["dw"], vscale(vsub(hi["w"], lo["w"]), 1 / (2 * h)))))
            t += 0.0371
        self.assertLess(worst_v, 1e-6)
        self.assertLess(worst_a, 1e-5)
        self.assertLess(worst_w, 1e-6)
        self.assertLess(worst_dw, 1e-5)

    def test_imu_at_rest_and_in_motion(self):
        rest = self.world.imu(0.0)
        self.assertAlmostEqual(rest["acc"][1], world.GRAVITY, places=12)
        self.assertEqual(rest["gyro"], [0.0, 0.0, 0.0])
        moving = max(vnorm(self.world.imu(t / 50.0)["gyro"]) for t in range(int(self.world.end * 50)))
        self.assertGreater(moving, 0.2)
        # Specific force rotated back to the room frame is acceleration minus gravity.
        t = 1.3
        head, _ = self.world.head(t)
        f = qrot(head["q"], self.world.imu(t)["acc"])
        self.assertLess(vnorm(vsub(f, vadd(head["a"], [0, world.GRAVITY, 0]))), 1e-12)

    def test_hand_model(self):
        for side in ("left", "right"):
            open_j = world.hand_joints_local(side, 0.0)
            closed = world.hand_joints_local(side, 1.0)
            self.assertEqual(len(open_j), 26)
            self.assertGreater(vnorm(vsub(open_j[interact.THUMB_TIP], open_j[interact.INDEX_TIP])), interact.PINCH_OPEN_M)
            self.assertLess(vnorm(vsub(closed[interact.THUMB_TIP], closed[interact.INDEX_TIP])), 1e-12)
            mid = vscale(vadd(open_j[interact.THUMB_TIP], open_j[interact.INDEX_TIP]), 0.5)
            self.assertLess(vnorm(vsub(mid, world.pinch_point(side))), 1e-12)
        self.assertLess(world.hand_joints_local("right", 0)[interact.THUMB_TIP][0], 0)   # thumb on the inner side
        self.assertGreater(world.hand_joints_local("left", 0)[interact.THUMB_TIP][0], 0)

    @staticmethod
    def _straightness(joints):
        """How straight index to little finger are, 0..1: knuckle to tip over the length of the
        three segments (the measure `open` of desktop/docs/05-shell.md, 5.4)."""
        def dist(a, b):
            return vnorm(vsub(joints[a], joints[b]))
        r = sum(dist(k, k + 3) / (dist(k, k + 1) + dist(k + 1, k + 2) + dist(k + 2, k + 3))
                for k in (7, 12, 17, 22)) / 4
        return min(1.0, max(0.0, (r - 0.55) / 0.40))

    def test_fingers_stretch_and_curl(self):
        for side in ("left", "right"):
            self.assertEqual(world.hand_joints_local(side, 0.3), world.hand_joints_local(side, 0.3, 1.0))
            self.assertGreaterEqual(self._straightness(world.hand_joints_local(side, 0.0, 1.0)), 0.9)
            self.assertGreaterEqual(self._straightness(world.hand_joints_local(side, 1.0, 1.0)), 0.9)
            self.assertLess(self._straightness(world.hand_joints_local(side, 0.0, 0.0)), 0.3)
            last = -1.0
            for k in range(11):
                straight = k / 10
                measure = self._straightness(world.hand_joints_local(side, 0.0, straight))
                self.assertGreaterEqual(measure, last)
                last = measure
                # A pinch opens and closes the same way whatever the other fingers do, and looks the same in the end.
                tips = []
                for i in range(21):
                    j = world.hand_joints_local(side, i / 20, straight)
                    tips.append(vnorm(vsub(j[interact.THUMB_TIP], j[interact.INDEX_TIP])))
                self.assertGreater(tips[0], interact.PINCH_OPEN_M)
                self.assertLess(tips[-1], 1e-12)
                self.assertEqual(tips, sorted(tips, reverse=True))
                self.assertLess(vnorm(vsub(j[interact.INDEX_TIP], world.pinch_point(side))), 1e-12)
                self.assertEqual(j[:11], world.hand_joints_local(side, 1.0)[:11])     # thumb and index finger

    def _world(self, steps, **more):
        return world.World(room.load(self.room_path), {"steps": steps, **more})

    def _hand_at(self, w, side, t):
        head, (yaw, dyaw) = w.head(t)
        return head, w.hand(side, t, head, yaw, dyaw)

    def test_open_step(self):
        w = self._world([{"do": "open", "effector": "hand_left", "value": 0.0, "dur": 0.5},
                         {"do": "grip", "effector": "hand_left", "value": 1.0, "dur": 0.2},
                         {"do": "grip", "effector": "hand_left", "value": 0.0, "dur": 0.2},
                         {"do": "open", "effector": "hand_left", "value": 1.0, "dur": 0.5}])
        rest = self._hand_at(w, "left", 0.0)[1]
        fist = self._hand_at(w, "left", 0.5)[1]
        self.assertGreaterEqual(self._straightness([j[:3] for j in rest["joints"]]), 0.9)
        self.assertLess(self._straightness([j[:3] for j in fist["joints"]]), 0.3)
        self.assertEqual(fist["wrist"], rest["wrist"])
        pinched = self._hand_at(w, "left", 0.7)[1]["joints"]
        self.assertLess(vnorm(vsub(pinched[interact.THUMB_TIP][:3], pinched[interact.INDEX_TIP][:3])), 1e-12)
        self.assertEqual(self._hand_at(w, "left", 1.4)[1], rest)
        self.assertEqual(self._hand_at(w, "right", 0.5)[1], self._hand_at(w, "right", 0.0)[1])

    def test_wrist_step(self):
        """The raised palm of 5.4: in front of the head, turned to it, fingers up."""
        for side, x in (("right", 0.10), ("left", -0.10)):
            e, point = "hand_" + side, [x, 1.50, 0.20]
            w = self._world([{"do": "reach", "effector": e, "point": point, "dur": 0.4},
                             {"do": "wrist", "effector": e, "yaw_deg": 180, "pitch_deg": 90, "dur": 0.4},
                             {"do": "wrist", "effector": e, "roll_deg": 30, "dur": 0.4},
                             {"do": "wrist", "effector": e, "yaw_deg": 0, "pitch_deg": 0, "roll_deg": 0, "dur": 0.4}])
            before = self._hand_at(w, side, 0.4)[1]
            head, hand = self._hand_at(w, side, 0.8)
            q = hand["joints"][0][3:]
            self.assertEqual(q, hand["wrist"]["q"])
            to_head = vsub(head["p"], hand["joints"][0][:3])
            self.assertAlmostEqual(math.degrees(v_angle(qrot(q, [0, -1, 0]), to_head)), 27.2, delta=0.1)
            self.assertLess(v_angle(qrot(q, [0, 0, -1]), [0, 1, 0]), 1e-9)
            # The hand turns about the point where the finger tips meet; that point stays where it was put.
            for t in (0.4, 0.55, 0.8, 1.0, 1.2):
                j = self._hand_at(w, side, t)[1]["joints"]
                tips = vscale(vadd(j[interact.THUMB_TIP][:3], j[interact.INDEX_TIP][:3]), 0.5)
                self.assertLess(vnorm(vsub(tips, point)), 1e-12)
            # Roll turns about the fingers, counter-clockwise for somebody who looks along them.
            rolled = self._hand_at(w, side, 1.2)[1]["joints"][0][3:]
            self.assertLess(q_angle(rolled, qmul(q, q_axis_angle([0, 0, 1], math.radians(30)))), 1e-12)
            self.assertEqual(self._hand_at(w, side, 1.6)[1], before)
        # The forearm turns with the body, and the hand with it.
        w = self._world([{"do": "wrist", "effector": "hand_right", "pitch_deg": 40, "dur": 0.0},
                         {"do": "turn", "yaw_deg": 70, "dur": 0.5}])
        q = self._hand_at(w, "right", 0.5)[1]["wrist"]["q"]
        self.assertLess(q_angle(q, q_yaw_pitch(math.radians(70), math.radians(40))), 1e-12)

    def test_look_along_a_direction_of_the_head(self):
        w = self._world([{"do": "look", "yaw_deg": 20, "pitch_deg": -12, "dur": 0.2},
                         {"do": "parallel", "steps": [[{"do": "turn", "yaw_deg": -50, "pitch_deg": 15, "dur": 1.0}],
                                                      [{"do": "walk", "to": [0.8, -0.4], "dur": 1.0}]]},
                         {"do": "look", "object": "cup", "dur": 0.2},
                         {"do": "look", "yaw_deg": -15, "dur": 0.2},
                         {"do": "look", "dur": 0.2}])

        def gaze(t):
            head, _ = w.head(t)
            return head, w.gaze(t, head)["dir"]

        def along(yaw, pitch):
            return qrot(q_yaw_pitch(math.radians(yaw), math.radians(pitch)), [0, 0, -1])
        self.assertLess(v_angle(gaze(0.0)[1], [0, 0, -1]), 1e-12)
        for t in (0.2, 0.5, 0.9, 1.2):
            self.assertLess(v_angle(gaze(t)[1], along(20, -12)), 1e-12)
        self.assertLess(gaze(0.2)[1][0], 0.0)                           # left is negative x, down negative y
        self.assertLess(gaze(0.2)[1][1], 0.0)
        head, d = gaze(1.4)
        cup = room.object_by_id(room.load(self.room_path), "cup")["pose"]["p"]
        self.assertLess(v_angle(qrot(head["q"], d), vsub(cup, head["p"])), 1e-12)
        self.assertLess(v_angle(gaze(1.6)[1], along(-15, 0)), 1e-12)    # an angle that is not given is 0
        self.assertLess(v_angle(gaze(1.8)[1], [0, 0, -1]), 1e-12)

    def test_the_new_steps_are_neutral_at_rest(self):
        """wrist, open and look along a direction, all at their rest values, change nothing."""
        scn = load_scenario()
        rest = [{"do": "look", "yaw_deg": 0, "pitch_deg": 0}]
        for e in ("hand_left", "hand_right"):
            rest += [{"do": "wrist", "effector": e, "yaw_deg": 0, "pitch_deg": 0, "roll_deg": 0},
                     {"do": "open", "effector": e, "value": 1}]
        scn["steps"] = rest + scn["steps"]
        m = world.generate(self.room_path, scn, os.path.join(self.tmp.name, "neutral"))
        self.assertEqual(m["inputs_sha256"], self.manifest["inputs_sha256"])

    def test_a_recording_with_the_new_steps_is_valid(self):
        d = os.path.join(self.tmp.name, "palm")
        e = {"effector": "hand_right", "dur": 0.3}
        world.generate(self.room_path, {"steps": [
            {"do": "parallel", "steps": [[{"do": "reach", "point": [0.1, 1.5, 0.2], **e}],
                                         [{"do": "wrist", "yaw_deg": 180, "pitch_deg": 90, **e}],
                                         [{"do": "open", "value": 0.4, **e}],
                                         [{"do": "look", "yaw_deg": 5, "pitch_deg": -20, "dur": 0.3}]]},
            {"do": "grip", "value": 1, **e}]}, d)
        self.assertEqual(recording.validate(d), [])
        self.assertEqual(pack.parse(pack.build(d))["frames"], recording.Recording(d).manifest["frames"])

    def test_gaze_points_at_the_object(self):
        rec = recording.Recording(self.rec)
        events = rec.stream("expect_events")
        enter = next(e for e in events if e["type"] == "gaze_enter" and e["object"] == "cup")
        head = rec.stream("head")[enter["frame"] - 1]
        gaze = rec.stream("gaze")[enter["frame"] - 1]
        cup = room.object_by_id(rec.room(), "cup")
        d = qrot(head["q"], gaze["dir"])
        self.assertIsNotNone(interact.ray_box(head["p"], d, cup["pose"]["p"], [s / 2 for s in cup["size"]], [0, 0, 0, 1]))

    def test_expected_events_tell_the_story(self):
        ev = [(e["type"], e.get("object"), e.get("by"))
              for e in recording.Recording(self.rec).stream("expect_events")]
        self.assertIn(("grab", "cup", "hand_right"), ev)
        self.assertIn(("release", "cup", "hand_right"), ev)
        self.assertIn(("grab", "box", "ctrl_left"), ev)
        self.assertIn(("release", "box", "ctrl_left"), ev)
        self.assertLess(ev.index(("gaze_enter", "cup", None)), ev.index(("grab", "cup", "hand_right")))
        rel = next(e for e in recording.Recording(self.rec).stream("expect_events") if e["type"] == "release")
        self.assertLess(vnorm(vsub(rel["p"], [0.62, 0.77, -1.32])), 1e-9)

    def test_pressed_buttons_are_touched(self):
        ctrl = recording.Recording(self.rec).stream("controllers")
        self.assertTrue(any(c["left"]["buttons"] == ["primary", "primary_touch"] for c in ctrl))
        for c in ctrl:
            self.assertEqual("trigger_touch" in c["right"]["buttons"], c["right"]["trigger"] > 0.0)

    def test_scenario_errors(self):
        r = room.load(self.room_path)
        for steps in ([{"do": "fly"}], [{"do": "look", "object": "unicorn", "dur": 1}],
                      [{"do": "grab", "effector": "foot", "object": "cup", "dur": 1}],
                      [{"do": "parallel", "steps": [[{"do": "walk", "to": [0, 0], "dur": 1}],
                                                    [{"do": "walk", "to": [1, 0], "dur": 1}]]}]):
            with self.assertRaises(world.ScenarioError):
                world.World(r, {"steps": steps})

    def test_nonsense_for_hands_and_eyes_is_refused(self):
        d = os.path.join(self.tmp.name, "nonsense")
        wrist = {"do": "wrist", "effector": "hand_left", "dur": 0.2}
        opened = {"do": "open", "effector": "hand_left", "dur": 0.2}
        look = {"do": "look", "dur": 0.2}
        for step in (wrist, {**wrist, "yaw_deg": "90"}, {**wrist, "yaw_deg": float("nan")},
                     {**wrist, "pitch_deg": 1000}, {**wrist, "roll_deg": None}, {**wrist, "yaw_deg": True},
                     {**wrist, "yaw_deg": 10, "effector": "ctrl_left"}, {"do": "wrist", "yaw_deg": 10},
                     {**wrist, "yaw_deg": 10, "dur": -1},
                     opened, {**opened, "value": 1.5}, {**opened, "value": -0.1}, {**opened, "value": float("inf")},
                     {**opened, "value": [1]}, {**opened, "value": 1, "effector": "ctrl_right"},
                     {**opened, "value": 1, "effector": "head"},
                     {**look, "yaw_deg": 120}, {**look, "pitch_deg": "up"}, {**look, "yaw_deg": 10, "object": "cup"},
                     {**look, "pitch_deg": 10, "point": [0, 1, 0]}):
            with self.assertRaises(world.ScenarioError, msg=step):
                world.generate(self.room_path, {"steps": [step]}, d)
        for step in ({**wrist, "yaw_deg": 10}, {**opened, "value": 1}):
            with self.assertRaises(world.ScenarioError):
                world.generate(self.room_path, {"hands": False, "steps": [step]}, d)
            with self.assertRaises(world.ScenarioError):        # the same hand twice at the same time
                world.generate(self.room_path, {"steps": [{"do": "parallel", "steps": [[step], [step]]}]}, d)
        self.assertFalse(os.path.exists(d))


class PackTest(Base):
    def test_layout(self):
        data = pack.build(self.rec)
        p = pack.parse(data)
        m = self.manifest
        self.assertEqual(p["frames"], m["frames"])
        self.assertEqual(p["frame_interval_ns"], m["frame_interval_ns"])
        self.assertEqual(p["inputs_sha256"], m["inputs_sha256"])
        self.assertEqual(p["advance"], 0)
        rec = recording.Recording(self.rec)
        for name in ("head", "imu", "gaze", "hands", "controllers"):
            size, count, blob = p["streams"][name]
            self.assertEqual((size, count), (pack.REC_SIZE[name], m["streams"][name]["count"]))
            for i in (0, count // 2, count - 1):
                self.assertEqual(struct.unpack_from("<q", blob, i * size)[0], rec.stream(name)[i]["t"])
        # Values survive exactly (doubles).
        size, _, blob = p["streams"]["head"]
        k = 300
        vals = struct.unpack_from("<q19dII", blob, k * size)
        self.assertEqual(vals[20:], (1, 0))                             # tracked
        h = rec.stream("head")[k]
        self.assertEqual(list(vals[1:4]), h["p"])
        self.assertEqual(list(vals[4:8]), h["q"])
        self.assertEqual(list(vals[11:14]), h["w"])
        size, _, blob = p["streams"]["controllers"]
        frame = next(i for i, c in enumerate(rec.stream("controllers")) if c["left"]["buttons"])
        tracked, buttons = struct.unpack_from("<II", blob, frame * size + 8)
        self.assertEqual((tracked, buttons), (3, 1 | 1 << 5))           # tracked + connected; primary and its touch
        size, _, blob = p["streams"]["hands"]
        hr = rec.stream("hands")[k]["right"]
        off = k * size + 8 + (16 + 56 + 26 * 56)                        # right hand
        self.assertEqual(struct.unpack_from("<IId", blob, off), (1, 0, hr["pinch"]))
        self.assertEqual(list(struct.unpack_from("<7d", blob, off + 16 + 56 + 10 * 56)), hr["joints"][10])

    def test_runs_cannot_be_packed(self):
        run = self._fake_run("packrun")
        with self.assertRaises(recording.RecordingError):
            pack.build(run)

    def _fake_run(self, name, mutate=None):
        """A run as the room application would write it, built from the true streams."""
        rec = recording.Recording(self.rec)
        d = os.path.join(self.tmp.name, name)
        os.makedirs(d, exist_ok=True)
        head, gaze, hands, ctrl = [], [], [], []
        m = rec.manifest
        truth = {n: rec.stream(n) for n in ("head", "imu", "gaze", "hands", "controllers")}
        scenario = rec.stream("scenario") if "scenario" in rec.streams else []
        states = expect.frame_states(m["frames"], m["frame_interval_ns"], scenario)
        for st, h, g, hd, c in expect.observations(truth, states):
            f, t = st.frame, st.t
            head.append({"t": t, "frame": f, "valid": h.get("tracked", True), "p": h["p"], "q": h["q"]})
            gaze.append({"t": t, "frame": f, "valid": g["valid"], "dir": g["dir"], "origin": h["p"]})
            hands.append({"t": t, "frame": f,
                          **{s: ({"tracked": True, "joints": hd[s]["joints"]} if hd[s]["tracked"] else {"tracked": False})
                             for s in ("left", "right")}})
            ctrl.append({"t": t, "frame": f,
                         **{s: {k2: c[s][k2] for k2 in ("tracked", "p", "q", "buttons", "trigger", "squeeze", "stick")
                                if k2 in c[s]} for s in ("left", "right")}})
        streams = {"obs_head": head, "obs_gaze": gaze, "obs_hands": hands, "obs_controllers": ctrl,
                   "events": copy.deepcopy(rec.stream("expect_events"))}
        if mutate:
            mutate(streams)
        recording.write(d, rec.room_path(), streams, kind="run", name=m["name"],
                        frame_interval_ns=m["frame_interval_ns"], frames=m["frames"], duration_ns=m["duration_ns"],
                        extra={"replayed": {"inputs_sha256": m["inputs_sha256"], "name": m["name"]},
                               "backend": "test"})
        return d


class CompareTest(PackTest):
    def test_identical_runs_pass(self):
        a, b = self._fake_run("a"), self._fake_run("b")
        self.assertEqual(recording.validate(a), [])
        rep = compare.compare_runs(a, b)
        self.assertTrue(rep.passed, rep.lines)
        rep = compare.check_against_recording(self.rec, a)
        self.assertTrue(rep.passed, rep.lines)

    def test_any_difference_fails_the_frame_rule(self):
        a = self._fake_run("a2")

        def nudge(s):
            s["obs_head"][400]["p"][0] += 1e-9

        def late_grab(s):
            e = next(e for e in s["events"] if e["type"] == "grab")
            e["frame"] += 1
            e["t"] += 13888889

        def other_object(s):
            next(e for e in s["events"] if e["type"] == "grab")["object"] = "book"

        def missing_frame(s):
            del s["obs_gaze"][-1]

        for i, mutate in enumerate((nudge, late_grab, other_object, missing_frame)):
            rep = compare.compare_runs(a, self._fake_run(f"m{i}", mutate))
            self.assertFalse(rep.passed, mutate.__name__)

    def test_tolerance_check(self):
        def small(s):
            s["obs_head"][10]["p"][0] += 5e-6

        def big(s):
            s["obs_head"][10]["p"][0] += 5e-3

        def event(s):
            next(e for e in s["events"] if e["type"] == "grab")["object"] = "book"

        def button(s):
            s["obs_controllers"][10]["left"]["buttons"] = ["menu"]

        self.assertTrue(compare.check_against_recording(self.rec, self._fake_run("t0", small)).passed)
        for i, mutate in enumerate((big, event, button)):
            rep = compare.check_against_recording(self.rec, self._fake_run(f"t{i + 1}", mutate))
            self.assertFalse(rep.passed, mutate.__name__)

    def test_runs_of_different_recordings_do_not_compare(self):
        scn = load_scenario()
        scn["steps"][0]["dur"] = 0.5
        other = os.path.join(self.tmp.name, "other")
        world.generate(self.room_path, scn, other)
        a = self._fake_run("d1")
        saved = self.rec
        try:
            type(self).rec = other
            b = self._fake_run("d2")
        finally:
            type(self).rec = saved
        rep = compare.compare_runs(a, b)
        self.assertFalse(rep.passed)
        self.assertTrue(any("different inputs" in line for line in rep.lines))
        self.assertFalse(compare.check_against_recording(self.rec, b).passed)


class EventsTourTest(unittest.TestCase):
    """The scenario with scheduled events: tracking loss, disconnect, sleep, thermal, throttle, IPD."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.room_path = os.path.join(cls.tmp.name, "room.json")
        room.write(room.build_room(), cls.room_path)
        cls.rec = os.path.join(cls.tmp.name, "rec")
        cls.manifest = world.generate(cls.room_path, load_scenario("events-tour"), cls.rec)
        cls.r = recording.Recording(cls.rec)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_valid_and_packs(self):
        self.assertEqual(recording.validate(self.rec), [])
        p = pack.parse(pack.build(self.rec))
        size, count, blob = p["streams"]["scenario"]
        self.assertEqual((size, count), (32, len(self.r.stream("scenario"))))
        t, code, _, value, _ = struct.unpack_from("<qII2d", blob, 0)
        self.assertEqual((t, code, value), (700000000, pack.SCENARIO_CODES["thermal"], 41.5))

    def test_streams_carry_the_losses(self):
        head = self.r.stream("head")
        lost = [k for k, h in enumerate(head) if not h.get("tracked", True)]
        self.assertTrue(lost and all("p" in head[k] for k in lost))          # the true pose is still recorded
        ctrl = self.r.stream("controllers")
        off = [c["right"] for c in ctrl if not c["right"].get("connected", True)]
        self.assertTrue(off)
        self.assertTrue(all(not c["tracked"] and c["buttons"] == [] and c["squeeze"] == 0.0 for c in off))
        self.assertTrue(any(not g["valid"] for g in self.r.stream("gaze")))
        self.assertTrue(any(not h["left"]["tracked"] for h in self.r.stream("hands")))
        # Asleep: nothing at all is tracked.
        sleep = next(e["t"] for e in self.r.stream("scenario") if e["type"] == "sleep")
        k = sleep // self.manifest["frame_interval_ns"] + 2
        self.assertFalse(head[k].get("tracked", True))
        self.assertFalse(ctrl[k]["left"]["tracked"] or ctrl[k]["right"]["tracked"])
        self.assertFalse(self.r.stream("hands")[k]["left"]["tracked"] or self.r.stream("hands")[k]["right"]["tracked"])
        self.assertFalse(self.r.stream("gaze")[k]["valid"])

    def test_frame_states(self):
        m = self.manifest
        states = expect.frame_states(m["frames"], m["frame_interval_ns"], self.r.stream("scenario"))
        self.assertEqual(states[0].temperature, expect.DEFAULT_TEMPERATURE_C)
        self.assertIsNone(states[0].ipd_mm)
        first = next(s for s in states if s.ipd_mm is not None)
        self.assertGreaterEqual(first.t, 700000000)                      # not before the event ...
        self.assertLess(first.t - 700000000, m["frame_interval_ns"])     # ... and in the first frame after it
        self.assertEqual(first.temperature, 41.5)
        # Throttled: the queues are refreshed every third frame, then every frame again.
        throttled = [s for s in states if s.throttle == 3]
        self.assertTrue(throttled)
        held = [s for s in throttled if s.source != s.frame]
        self.assertAlmostEqual(len(held) / len(throttled), 2 / 3, delta=0.02)
        self.assertTrue(all(0 <= s.frame - s.source < 3 for s in throttled))
        self.assertTrue(all(s.source == s.frame for s in states if s.throttle == 1))
        self.assertTrue(any(s.asleep for s in states) and not states[-1].asleep)

    def test_expected_events(self):
        ev = [(e["type"], e.get("object"), e.get("by")) for e in self.r.stream("expect_events")]
        for needed in (("tracking_lost", "head", None), ("tracking_found", "head", None),
                       ("tracking_lost", "ctrl_right", None), ("tracking_lost", "hand_left", None),
                       ("grab", "cup", "hand_right"), ("grab", "book", "ctrl_left"), ("haptic", None, "ctrl_left")):
            self.assertIn(needed, ev)
        # Without a head pose there is no gaze and no hand either.
        k = ev.index(("tracking_lost", "head", None))
        self.assertEqual(ev[k + 1:k + 4], [("tracking_lost", "gaze", None), ("tracking_lost", "hand_left", None),
                                           ("tracking_lost", "hand_right", None)])
        ipd = [e["value"] for e in self.r.stream("expect_events") if e["type"] == "ipd_change"]
        self.assertEqual(ipd, [0.066, 0.0585, 0.08])                     # 95 mm is clamped to 80
        # A grab made while throttled is seen on a frame that brought new data.
        states = expect.frame_states(self.manifest["frames"], self.manifest["frame_interval_ns"],
                                     self.r.stream("scenario"))
        grab = next(e for e in self.r.stream("expect_events") if e["type"] == "grab")
        self.assertEqual(states[grab["frame"] - 1].throttle, 3)
        self.assertEqual(states[grab["frame"] - 1].source, grab["frame"])

    def test_expected_imu(self):
        m = self.manifest
        states = expect.frame_states(m["frames"], m["frame_interval_ns"], self.r.stream("scenario"))
        truth = {"imu": self.r.stream("imu")}
        ev = expect.expected_imu(truth, states, m["frame_interval_ns"])
        self.assertEqual(len(ev), 2 * len(truth["imu"]))
        self.assertEqual([e[1] for e in ev[:4]], ["acc", "gyro", "acc", "gyro"])
        temps = [e[3] for e in ev]
        self.assertEqual(sorted(set(temps)), [30.0, 36.0, 41.5])
        # A sample is written in the first frame at or after its time, with that frame's temperature.
        k = next(i for i, e in enumerate(ev) if e[3] == 41.5)
        frame_t = next(s.t for s in states if s.temperature == 41.5)
        self.assertGreater(ev[k][0], frame_t - m["frame_interval_ns"])
        self.assertLessEqual(ev[k][0], frame_t)

    def test_bad_scenario_records(self):
        for rec in ({"t": 0, "type": "earthquake"}, {"t": 0, "type": "throttle", "value": 0.5},
                    {"t": 0, "type": "ipd", "value": 0.064}, {"t": 0, "type": "thermal"}):
            d = os.path.join(self.tmp.name, "bad")
            streams = {n: self.r.stream(n) for n in self.r.streams}
            streams["scenario"] = [rec]
            recording.write(d, self.room_path, streams, frame_interval_ns=self.manifest["frame_interval_ns"],
                            frames=self.manifest["frames"], duration_ns=self.manifest["duration_ns"])
            self.assertTrue(any(p.startswith("scenario[0]") for p in recording.validate(d)), rec)


class TrackTest(unittest.TestCase):
    def setUp(self):
        self.ch = world.Channel([0.0, 1.0])
        self.points = [(0.0, [0.0, 1.0]), (0.5, [0.3, 1.2]), (1.0, [0.9, 1.0]), (1.3, [0.9, 0.4]), (2.0, [0.1, 0.0])]
        self.ch.track(self.points)

    def test_passes_through_the_points_and_rests_at_the_ends(self):
        for t, v in self.points:
            val, _, _ = self.ch.at(t)
            self.assertAlmostEqual(val[0], v[0], places=12)
            self.assertAlmostEqual(val[1], v[1], places=12)
        for t in (0.0, 2.0, 5.0):
            _, d1, d2 = self.ch.at(t)
            self.assertEqual((d1, d2), ([0.0, 0.0], [0.0, 0.0]))

    def test_derivatives_are_analytic_and_continuous(self):
        h = 1e-5
        t = 0.01
        while t < 1.99:
            _, d1, d2 = self.ch.at(t)
            lo, lo1, _ = self.ch.at(t - h)
            hi, hi1, _ = self.ch.at(t + h)
            for k in range(2):
                self.assertAlmostEqual(d1[k], (hi[k] - lo[k]) / (2 * h), delta=1e-6)
                self.assertAlmostEqual(d2[k], (hi1[k] - lo1[k]) / (2 * h), delta=1e-4)
            t += 0.0173
        # No jump in value, velocity or acceleration at the knots.
        for t, _ in self.points[1:-1]:
            a, b = self.ch.at(t - 1e-9), self.ch.at(t + 1e-9)
            for part, tol in ((0, 1e-7), (1, 1e-6), (2, 1e-4)):
                for k in range(2):
                    self.assertAlmostEqual(a[part][k], b[part][k], delta=tol)

    def test_a_track_cannot_overlap_a_move(self):
        with self.assertRaises(world.ScenarioError):
            self.ch.move(1.5, 1.0, [0.0, 0.0])
        self.ch.move(2.0, 1.0, [0.0, 0.0])
        with self.assertRaises(world.ScenarioError):
            world.Channel([0.0]).track([(0.0, [0.0]), (0.0, [1.0])])


class DriveTest(unittest.TestCase):
    def setUp(self):
        self.room = room.build_room()
        self.log = drive.load_log(os.path.join(SCENARIOS, "drive-sample.jsonl"))

    def test_sample_log_tells_its_story(self):
        scn, notes = drive.to_scenario(self.room, self.log)
        self.assertEqual(notes, ["7.90 s: ctrl_left holds nothing to release"])
        acts = [(s["do"], s.get("effector"), s.get("object")) for s in scn["timeline"]]
        self.assertEqual(acts[:4], [("look", None, "cup"), ("grab", "hand_right", "cup"),
                                    ("carry", "hand_right", None), ("release", "hand_right", None)])
        self.assertIn(("grab", "ctrl_left", "cup"), acts)
        self.assertIn(("press", "ctrl_right", None), acts)
        points = scn["steps"][0]["points"]
        self.assertEqual(points[-1][0], 9.0)
        self.assertEqual(len(points), 181)                               # one point per 50 ms
        with tempfile.TemporaryDirectory() as d:
            rp = os.path.join(d, "room.json")
            room.write(self.room, rp)
            m = world.generate(rp, scn, os.path.join(d, "rec"))
            self.assertEqual(recording.validate(os.path.join(d, "rec")), [])
            ev = [(e["type"], e.get("object"), e.get("by"))
                  for e in recording.Recording(os.path.join(d, "rec")).stream("expect_events")]
            self.assertIn(("grab", "cup", "hand_right"), ev)
            self.assertIn(("grab", "cup", "ctrl_left"), ev)
            self.assertIn(("haptic", None, "ctrl_left"), ev)
            self.assertGreater(m["frames"], 9 * 72)

    def test_conversion_is_deterministic_and_order_independent(self):
        a, _ = drive.to_scenario(self.room, self.log)
        b, _ = drive.to_scenario(self.room, list(reversed(self.log)))
        self.assertEqual(a, b)
        # Feeding the events while time passes (the live tool) gives the same scenario.
        s = drive.DriveSession(self.room)
        for ev in self.log:
            s.advance(ev["t"] / 1000.0 - 0.02)
            s.feed(ev)
        s.advance(9.0)
        self.assertEqual(s.scenario(), a)

    def test_walking_and_turning(self):
        m = drive.DriveModel(self.room, {"pos": [0.0, 0.0]})
        m.key("w", True)
        for _ in range(20):
            m.tick()
        self.assertAlmostEqual(m.z, -1.0, places=9)                      # 1 s forward at 1 m/s is -Z
        self.assertAlmostEqual(m.x, 0.0, places=9)
        m.key("w", False)
        m.key("Left", True)
        for _ in range(20):
            m.tick()
        self.assertAlmostEqual(math.degrees(m.yaw), 90.0, places=9)      # left is positive yaw
        m.key("Left", False)
        m.key("w", True)
        for _ in range(100):
            m.tick()
        self.assertAlmostEqual(m.x, -2.5 + drive.WALL_MARGIN, places=9)  # stops at the wall
        m.mouse(100, -2000)
        self.assertAlmostEqual(math.degrees(m.yaw), 75.0, places=9)
        self.assertAlmostEqual(m.pitch, drive.PITCH_LIMIT, places=12)    # pitch is limited

    def test_events_after_the_end_are_ignored(self):
        a, _ = drive.to_scenario(self.room, self.log)
        b, _ = drive.to_scenario(self.room, self.log + [{"t": 9500, "key": "w", "down": True}])
        self.assertEqual(a, b)

    def test_bad_logs(self):
        for ev in ({"t": -1, "end": True}, {"t": 0, "key": "x", "down": True}, {"t": 0, "key": "w"},
                   {"t": 0, "mouse": [1]}, {"t": 0}, "w"):
            with self.assertRaises(drive.DriveError):
                drive.to_scenario(self.room, [ev])
        s = drive.DriveSession(self.room)
        s.feed({"t": 100, "key": "w", "down": True})
        with self.assertRaises(drive.DriveError):
            s.feed({"t": 50, "key": "w", "down": False})

    def test_nothing_to_grab(self):
        scn, notes = drive.to_scenario(self.room, [{"t": 100, "key": "g", "down": True}, {"t": 500, "end": True}],
                                       start={"pos": [-2.0, 1.5]})
        self.assertEqual(scn["timeline"], [])
        self.assertEqual(len(notes), 1)


class FakeTk:
    """Just enough of tkinter to run the live tool's window code without a display."""

    class TclError(Exception):
        pass

    class _Widget:
        def __init__(self, *a, **k):
            self.calls = []

        def __getattr__(self, name):
            def call(*a, **k):
                self.calls.append(name)
                return len(self.calls)
            return call

    class Tk(_Widget):
        def __init__(self):
            super().__init__()
            self.timers = {}
            self.bindings = {}
            self.destroyed = False

        def bind(self, seq, fn):
            self.bindings[seq] = fn

        def after(self, ms, fn):
            self.timers[len(self.timers) + 1] = fn
            return len(self.timers)

        def after_cancel(self, ident):
            self.timers[ident] = None

        def destroy(self):
            self.destroyed = True

    Canvas = _Widget
    Label = _Widget


class Ev:
    def __init__(self, keysym=None, x=0, y=0):
        self.keysym, self.x, self.y = keysym, x, y


class LiveToolTest(unittest.TestCase):
    """The window code of tools/psl-drive, driven by fake events (no display, no real time)."""

    def setUp(self):
        import importlib.machinery
        import importlib.util
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools", "psl-drive")
        loader = importlib.machinery.SourceFileLoader("psl_drive_tool", path)
        spec = importlib.util.spec_from_loader("psl_drive_tool", loader)
        self.tool = importlib.util.module_from_spec(spec)
        sys.dont_write_bytecode = True
        loader.exec_module(self.tool)
        self.clock = [100.0]
        self.tool.time.monotonic = lambda: self.clock[0]
        self.app = self.tool.App(FakeTk, room.build_room(), "/nonexistent", 72, None)

    def tearDown(self):
        import time
        self.tool.time.monotonic = time.monotonic

    def at(self, seconds):
        self.clock[0] = 100.0 + seconds
        self.app.tick()

    def test_session(self):
        app = self.app
        self.at(0.2)
        app.on_press(Ev("w"))
        app.on_press(Ev("w"))                       # held key: one event only
        self.at(0.6)
        app.on_release(Ev("w"))                     # key repeat: release followed by press ...
        app.on_press(Ev("w"))                       # ... is not a release
        self.assertIsNone(app.root.timers[max(app.root.timers)])
        self.at(1.2)
        app.on_release(Ev("w"))
        app.root.timers[max(app.root.timers)]()     # the debounce timer fires: now it is released
        app.on_button(Ev(x=100, y=100))
        app.on_drag(Ev(x=60, y=130))
        app.on_drag(Ev(x=60, y=130))                # no movement: no event
        app.on_press(Ev("L"))                       # caps lock does not matter
        app.on_press(Ev("F5"))                      # unknown keys are ignored
        self.at(2.0)
        self.assertIn("create_polygon", app.canvas.calls)
        self.assertIn("create_line", app.canvas.calls)
        app.on_press(Ev("Return"))
        self.assertTrue(app.root.destroyed)
        kinds = [("key", e["key"], e["down"]) if "key" in e else ("mouse", *e["mouse"]) if "mouse" in e else ("end",)
                 for e in app.log]
        self.assertEqual(kinds, [("key", "w", True), ("key", "w", False), ("mouse", -40, 30), ("key", "l", True),
                                 ("key", "l", False), ("end",)])
        self.assertEqual([e["t"] for e in app.log], [200, 1200, 1200, 1200, 2000, 2000])
        # The saved log converts to the same scenario the live preview built.
        scn, _ = drive.to_scenario(app.room, app.log)
        app.session.advance(2.0)
        self.assertEqual(scn["timeline"], app.session.timeline)
        self.assertEqual(scn["steps"][0]["points"], app.session.points)
        self.assertAlmostEqual(app.session.model.z, 0.6 - 1.0, places=9)     # walked 1 s forward
        # An event stamped exactly on a tick boundary belongs to the next tick, live and offline.
        self.assertEqual(scn["steps"][0]["points"][4][2], 0.6)
        self.assertEqual(scn["steps"][0]["points"][5][2], 0.55)

    def test_closing_the_window_ends_the_session_once(self):
        self.at(0.5)
        self.app.finish()
        self.app.finish()
        self.assertEqual([e for e in self.app.log if e.get("end")], [{"t": 500, "end": True}])


class RealtimeCheckTest(Base):
    """psl-sim check-realtime on runs built from the trajectory itself."""

    def run_dir(self, name, mutate=None, step_ms=10, stall_every=0, stall_at=None, stall_ms=400):
        rec = recording.Recording(self.rec)
        w = world.World(rec.room(), rec.manifest["scenario"])
        head, gaze, hands, ctrl = [], [], [], []
        t, f = 0, 0
        while t <= rec.manifest["duration_ns"]:
            f += 1
            ts = t * 1e-9
            h, (yaw, dyaw) = w.head(ts)
            head.append({"t": t, "frame": f, "valid": True, "p": h["p"], "q": h["q"]})
            g = w.gaze(ts, h)
            gaze.append({"t": t, "frame": f, "valid": g["valid"], "dir": g["dir"], "origin": h["p"]})
            hands.append({"t": t, "frame": f, **{s: w.hand(s, ts, h, yaw, dyaw) for s in ("left", "right")}})
            ctrl.append({"t": t, "frame": f, **{s: w.controller(s, ts, h, yaw, dyaw) for s in ("left", "right")}})
            t += step_ms * 1000000
            if f == stall_at or (stall_every and f % stall_every == 0):
                t += stall_ms * 1000000         # the host stood still after this frame
        streams = {"obs_head": head, "obs_gaze": gaze, "obs_hands": hands, "obs_controllers": ctrl,
                   "events": copy.deepcopy(rec.stream("expect_events"))}
        if mutate:
            mutate(streams)
        d = os.path.join(self.tmp.name, name)
        m = rec.manifest
        recording.write(d, rec.room_path(), streams, kind="run", name=m["name"], advance="realtime",
                        frame_interval_ns=m["frame_interval_ns"], frames=len(head), duration_ns=head[-1]["t"],
                        extra={"replayed": {"inputs_sha256": m["inputs_sha256"], "name": m["name"]}})
        return d

    def test_exact_run_passes_and_frame_runs_are_refused(self):
        rep = compare.check_realtime(self.rec, self.run_dir("rt-ok"))
        self.assertTrue(rep.passed, rep.lines)
        rep = compare.check_realtime(self.rec, PackTest._fake_run(self, "rt-frame"))
        self.assertFalse(rep.passed)

    def test_values_outside_the_tolerance_fail(self):
        def off(s):
            s["obs_controllers"][500]["left"]["p"][0] += 0.2
        self.assertFalse(compare.check_realtime(self.rec, self.run_dir("rt-off", off)).passed)

        def event(s):
            del s["events"][3]
        self.assertFalse(compare.check_realtime(self.rec, self.run_dir("rt-event", event)).passed)

    def test_a_host_stall_is_left_out_but_many_are_not(self):
        def late(s):
            s["obs_controllers"][500]["left"]["p"][0] += 0.5       # frame 501: read long after its timestamp

        # ... because the host stood still for 0.4 s during that frame: left out, the run passes.
        rep = compare.check_realtime(self.rec, self.run_dir("rt-stall", late, stall_at=501))
        self.assertTrue(rep.passed, rep.lines)
        self.assertTrue(any("left out" in line for line in rep.lines))
        # The same wrong value without a stall is a failure.
        self.assertFalse(compare.check_realtime(self.rec, self.run_dir("rt-nostall", late)).passed)
        # A run that stalls all the time is not a realtime run worth judging.
        rep = compare.check_realtime(self.rec, self.run_dir("rt-many", stall_every=20, stall_ms=150))
        self.assertFalse(rep.passed)
        self.assertTrue(any("more than 2%" in line for line in rep.lines))


class CameraTest(Base):
    """The room's camera frames: hand-computed pixels, determinism, the Stage B directory layout."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        import shutil
        if not (shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")):
            raise unittest.SkipTest("no C compiler for psl-camrender")
        cls.renderer, cls.renderer_tmp = camera.find_renderer()

    @classmethod
    def tearDownClass(cls):
        import shutil
        if cls.renderer_tmp:
            shutil.rmtree(cls.renderer_tmp, ignore_errors=True)
        super().tearDownClass()

    def render_one(self, p, q, w=320, h=240, f=320.0, moved=()):
        """One image of the generated room from a camera at pose (p, q)."""
        import subprocess
        d = tempfile.mkdtemp(dir=self.tmp.name)
        scene, _ = camera.scene_lines(room.build_room())
        cam = {"w": w, "h": h, "fx": f, "fy": f, "cx": w / 2.0, "cy": h / 2.0}
        with open(os.path.join(d, "job"), "w") as fh:
            fh.write("\n".join(scene + [camera.frame_line("one.ppm", cam, (p, q), list(moved))]) + "\n")
        subprocess.run([self.renderer, os.path.join(d, "job"), d], check=True, stdout=subprocess.DEVNULL)
        return camera.read_ppm(os.path.join(d, "one.ppm"))

    def test_object_corners_land_on_the_pixels_worked_out_by_hand(self):
        # The cup is the box x 0.31..0.39, y 0.72..0.82, z -1.14..-1.06 (centre 0.35, 0.77, -1.1).
        # Camera at (0, 0.82, -0.26) looking along -Z, 320x240, fx = fy = 320, principal point (160, 120).
        # The cup's front face is 0.8 m ahead, so 1 m sideways is 320 / 0.8 = 400 px:
        #   left edge   x = 0.31 -> u = 160 + 400 * 0.31 = 284      right edge x = 0.39 -> u = 316
        #   top edge    y = 0.82 (camera height) -> v = 120         bottom edge y = 0.72 -> v = 120 + 400 * 0.10 = 160
        # so the front face covers exactly the pixels 284..315 x 120..159.
        img = self.render_one([0.0, 0.82, -0.26], [0.0, 0.0, 0.0, 1.0])
        front = [(230 * 160) >> 8, (40 * 160) >> 8, (40 * 160) >> 8]      # the cup's colour, front-face shade
        self.assertEqual(front, [143, 25, 25])
        for x, y in ((284, 120), (315, 120), (284, 159), (315, 159), (300, 140)):
            self.assertEqual(camera.pixel(img, x, y), front, (x, y))
        for x, y in ((283, 120), (316, 120), (284, 119), (315, 160), (283, 159), (316, 159)):
            self.assertNotEqual(camera.pixel(img, x, y), front, (x, y))
        # Just below the cup is the table top it stands on (the table's colour, top-face shade).
        self.assertEqual(camera.pixel(img, 300, 160), [150, 100, 60])
        # Straight ahead, above everything, is the front wall 1.74 m away.
        self.assertEqual(camera.pixel(img, 20, 10), [200, 210, 225])

    def test_floor_checker_and_wall_stripes(self):
        # Looking straight down from 1 m above the floor centre: -Z of the camera is -Y of the room,
        # image right is +X, image up is -Z. 1 m on the floor is 320 px, a 0.5 m square 160 px.
        s = math.sqrt(0.5)
        img = self.render_one([0.0, 1.0, 0.0], [-s, 0.0, 0.0, s])
        light, dark = [176, 140, 100], [(176 * 176) >> 8, (140 * 176) >> 8, (100 * 176) >> 8]
        # The floor is 5 m x 4 m around the origin; squares are counted from its (-2.5, +2.0) corner:
        # square (i, k) = (floor(2 * (x + 2.5)), floor(2 * (2 - z))), dark when i + k is odd.
        # x in [0, 0.5) is i = 5, x in [-0.5, 0) is i = 4; z in (-0.5, 0] is k = 4, z in (0, 0.5] is k = 3.
        self.assertEqual(camera.pixel(img, 240, 60), dark)       # x > 0, z < 0: 5 + 4
        self.assertEqual(camera.pixel(img, 80, 60), light)       # x < 0, z < 0: 4 + 4
        self.assertEqual(camera.pixel(img, 80, 180), dark)       # x < 0, z > 0: 4 + 3
        self.assertEqual(camera.pixel(img, 240, 180), light)     # x > 0, z > 0: 5 + 3
        self.assertEqual(camera.pixel(img, 159, 119), light)     # the four squares meet at the image centre
        self.assertEqual(camera.pixel(img, 160, 119), dark)
        self.assertEqual(camera.pixel(img, 159, 120), dark)
        self.assertEqual(camera.pixel(img, 160, 120), light)

    def test_a_moved_object_is_drawn_where_it_is(self):
        _, index = camera.scene_lines(room.build_room())
        img = self.render_one([0.0, 0.82, -0.26], [0.0, 0.0, 0.0, 1.0],
                              moved=[(index["cup"], [-0.35, 0.77, -1.1], [0.0, 0.0, 0.0, 1.0])])
        front = [143, 25, 25]
        self.assertNotEqual(camera.pixel(img, 300, 140), front)          # no longer on the right ...
        self.assertEqual(camera.pixel(img, 20, 140), front)              # ... but mirrored to the left: u = 160 - 140
        self.assertEqual(camera.pixel(img, 4, 120), front)               # x = -0.39 -> u = 4
        self.assertNotEqual(camera.pixel(img, 3, 120), front)

    def test_camera_directory(self):
        out = os.path.join(self.tmp.name, "cam")
        info = camera.render(self.rec, out, calib=camera.default_calib(160, 120), every=8, renderer=self.renderer)
        frames = self.manifest["frames"]
        self.assertEqual(info["frames"], 2 * ((frames + 7) // 8))
        with open(os.path.join(out, "calib.json")) as f:
            calib = json.load(f)
        self.assertEqual(sorted(calib), ["cameras", "eyes", "note", "plane_m"])
        self.assertEqual([c["pose"]["p"][0] for c in calib["cameras"]], [-0.032, 0.032])
        with open(os.path.join(out, "camera.jsonl")) as f:
            cams = [json.loads(line) for line in f]
        with open(os.path.join(out, "head.jsonl")) as f:
            heads = [json.loads(line) for line in f]
        self.assertEqual(len(heads), frames)
        self.assertEqual(sorted(heads[0]), ["p", "q", "sim_time_ns"])
        self.assertEqual([c["cam_frame"] for c in cams], list(range(1, len(cams) + 1)))
        self.assertEqual([c["camera_id"] for c in cams[:4]], [0, 1, 0, 1])
        self.assertTrue(all(a["sim_time_ns"] <= b["sim_time_ns"] for a, b in zip(cams, cams[1:])))
        truth = {h["t"]: h for h in recording.Recording(self.rec).stream("head")}
        for c in cams:
            self.assertEqual(sorted(c), ["cam_frame", "camera_id", "image", "pose", "sim_time_ns"])
            self.assertEqual(c["pose"], {"p": truth[c["sim_time_ns"]]["p"], "q": truth[c["sim_time_ns"]]["q"]})
            self.assertEqual(camera.read_ppm(os.path.join(out, c["image"]))[:2], (160, 120))
        self.assertEqual(cams[2]["sim_time_ns"], 8 * self.manifest["frame_interval_ns"])

        # Rendering again gives the same bytes, file for file.
        again = os.path.join(self.tmp.name, "cam-again")
        camera.render(self.rec, again, calib=camera.default_calib(160, 120), every=8, renderer=self.renderer)
        for name in sorted(os.listdir(out)):
            with open(os.path.join(out, name), "rb") as a, open(os.path.join(again, name), "rb") as b:
                self.assertEqual(a.read(), b.read(), name)

        # The carried cup is seen where the interaction rules put it: after the release its
        # centre projects (by hand: pinhole, camera 32 mm left of the head) onto a red pixel.
        rel = next(e for e in recording.Recording(self.rec).stream("expect_events") if e["type"] == "release")
        c = next(c for c in cams if c["camera_id"] == 0 and c["sim_time_ns"] >= rel["t"] + 500000000)
        hp, hq = c["pose"]["p"], c["pose"]["q"]
        cam_p = vadd(hp, qrot(hq, [-0.032, 0.0, 0.0]))
        local = qrot_inv(hq, vsub(vadd(rel["p"], [0.0, 0.05, 0.0]), cam_p))      # centre of the cup's top face
        self.assertLess(local[2], 0.0)
        u, v = 80 + 160 * local[0] / -local[2], 60 - 160 * local[1] / -local[2]
        if 2 <= u < 158 and 2 <= v < 118:
            r, g, b = camera.pixel(camera.read_ppm(os.path.join(out, c["image"])), int(u), int(v))
            self.assertTrue(r > 120 and g < 60 and b < 60, (r, g, b))
        else:
            self.fail("the released cup is outside this camera frame; pick another frame for the test")

    def test_runs_are_refused(self):
        with self.assertRaises(recording.RecordingError):
            camera.render(PackTest._fake_run(self, "camrun"), os.path.join(self.tmp.name, "x"), renderer=self.renderer)


class ScreenTest(Base):
    """psl-sim check-screen on small synthetic screenshots (the real ones come from QEMU)."""

    W, H, SCALE = 48, 40, 6

    def make(self, frame, state_frame=None):
        """A run directory with the two eye images of `frame`, drawn by the reference renderer
        from a fixed viewpoint with the scene of `state_frame` (default: the same frame)."""
        rec = recording.Recording(self.rec)
        tr = camera.object_tracks(rec)[(state_frame or frame) - 1]
        scene = render_ref.Scene(rec.room())
        scene.place(tr["poses"], tr["gaze"], tr["held"])
        run = os.path.join(self.tmp.name, "screen-run-%d-%s" % (frame, state_frame))
        os.makedirs(os.path.join(run, "shots"), exist_ok=True)
        images = {}
        for eye, dx in (("L", -0.03), ("R", 0.03)):
            # close to the table, looking down at where the cup stands and where it is carried to
            view = render_ref.View([0.5 + dx, 1.3, -0.75], q_yaw_pitch(0.0, -0.9), -0.8, 0.8, 0.7, -0.7, self.W, self.H)
            data = bytearray()
            for j in range(self.H):
                for i in range(self.W):
                    data += bytes(render_ref.pixel(scene, view, i, j)[0])
            with open(os.path.join(run, "shots", "shot-%06d-%s.ppm" % (frame, eye)), "wb") as f:
                f.write(b"P6\n%d %d\n255\n" % (self.W, self.H) + bytes(data))
            images[eye] = bytes(data)
        return run, images

    def screenshot(self, images, name, shift=0):
        """Both eye images side by side, each pixel SCALE x SCALE, plus the frame mark band."""
        s, w, h = self.SCALE, self.W, self.H
        sw, sh = 2 * w * s, h * s
        buf = bytearray(sw * sh * 3)
        for e, eye in enumerate("LR"):
            for j in range(h):
                row = bytearray()
                for i in range(w):
                    k = min(w - 1, max(0, i - shift))
                    row += images[eye][3 * (j * w + k):3 * (j * w + k) + 3] * s
                for y in range(j * s, (j + 1) * s):
                    o = 3 * (y * sw + e * w * s)
                    buf[o:o + len(row)] = row
        for y in range(sh - 8, sh):                      # the frame number band, bottom left
            for x in range(min(512, sw)):
                o = 3 * (y * sw + x)
                buf[o:o + 3] = b"\xff\x00\xff"
        path = os.path.join(self.tmp.name, name)
        with open(path, "wb") as f:
            f.write(b"P6\n%d %d\n255\n" % (sw, sh) + bytes(buf))
        return path

    def frames(self):
        ev = recording.Recording(self.rec).stream("expect_events")
        grab = next(e["frame"] for e in ev if e["type"] == "grab")
        gaze = next(e["frame"] for e in ev if e["type"] == "gaze_enter")
        return gaze + 20, grab + 10

    def test_screen_that_shows_the_eye_images_passes(self):
        gazed, held = self.frames()
        for frame, state in ((gazed, "gazed"), (held, "held")):
            run, images = self.make(frame)
            rep = screen.check_screen(self.rec, run, frame, self.screenshot(images, "ok.ppm"))
            self.assertTrue(rep.passed, rep.lines)
            self.assertTrue(any("cup (%s)" % state in line for line in rep.lines), rep.lines)

    def bilinear(self, images, name, shift=0):
        """Both eye images enlarged SCALE times with bilinear filtering, optionally moved `shift`
        eye-image pixels to the right."""
        sc, w, h = self.SCALE, self.W, self.H
        sw, sh = 2 * w * sc, h * sc
        buf = bytearray(sw * sh * 3)
        for e, eye in enumerate("LR"):
            img = (w, h, images[eye])
            for y in range(sh):
                for x in range(w * sc):
                    px = screen._ideal(img, sc, sc, x - shift * sc, y)
                    o = 3 * (y * sw + e * w * sc + x)
                    buf[o:o + 3] = bytes(px)
        path = os.path.join(self.tmp.name, name)
        with open(path, "wb") as f:
            f.write(b"P6\n%d %d\n255\n" % (sw, sh) + bytes(buf))
        return path

    def test_filtered_screen_passes_and_a_shift_of_two_pixels_fails(self):
        # A screen that is the eye image enlarged with filtering: every object, also a framed or
        # a held one next to other objects, is where it is expected. The same picture two
        # eye-image pixels to the right must fail on the centroid.
        gazed, held = self.frames()
        for frame in (gazed, held):
            run, images = self.make(frame)
            # (Only the centroid lines are looked at: these tiny pictures are mostly edges, so the
            # share of pixels that survive the filter unchanged is below the limit of that check.)
            rep = screen.check_screen(self.rec, run, frame, self.bilinear(images, "bil.ppm"))
            lines = [line for line in rep.lines if "off by" in line]
            self.assertTrue(lines and all(line.startswith("ok") and "off by (+0.00, +0.00)" in line for line in lines), rep.lines)
            rep = screen.check_screen(self.rec, run, frame, self.bilinear(images, "bil-shift.ppm", 2))
            self.assertFalse(rep.passed)
            self.assertTrue(any("FAIL" in line and "off by (+2.0" in line for line in rep.lines), rep.lines)

    def test_wrong_screens_fail(self):
        gazed, held = self.frames()
        run, images = self.make(gazed)
        # the picture two eye-image pixels to the right
        self.assertFalse(screen.check_screen(self.rec, run, gazed, self.screenshot(images, "shift.ppm", 2)).passed)
        # the screen shows the frame in which the cup is held
        _, other = self.make(held)
        self.assertFalse(screen.check_screen(self.rec, run, gazed, self.screenshot(other, "other.ppm")).passed)
        # the application drew the cup without the feedback the recording asks for
        run2, plain = self.make(held, state_frame=1)
        self.assertFalse(screen.check_screen(self.rec, run2, held, self.screenshot(plain, "plain.ppm")).passed)
        # no eye image for that frame
        self.assertFalse(screen.check_screen(self.rec, run, gazed + 1, self.screenshot(images, "none.ppm")).passed)


class MathTest(unittest.TestCase):
    def test_small_angles_are_measured_exactly(self):
        a = q_yaw_pitch(0.3, -0.2)
        for ang in (0.0, 1e-9, 1e-6, 1e-3, 1.0):
            b = qmul(a, q_yaw_pitch(ang, 0.0))
            self.assertAlmostEqual(q_angle(a, b), ang, delta=1e-12 + ang * 1e-9)
        # Rounding the quaternion to single precision must not look like a large rotation.
        f = [struct.unpack("<f", struct.pack("<f", c))[0] for c in a]
        self.assertLess(q_angle(a, f), 1e-6)
        self.assertLess(q_angle(a, [-c for c in a]), 1e-15)     # q and -q are the same rotation


class InteractionTest(unittest.TestCase):
    def setUp(self):
        self.room = room.build_room()
        self.it = interact.Interaction(self.room)
        self.cup = room.object_by_id(self.room, "cup")["pose"]["p"]

    def hand(self, p, dist):
        return {"hand_right": {"p": p, "q": [0, 0, 0, 1], "grip": dist}}

    def test_pinch_hysteresis_and_carry(self):
        it = self.it
        self.assertEqual(it.step(0, 1, None, self.hand(self.cup, 0.08)), [])
        self.assertEqual(it.step(1, 2, None, self.hand(self.cup, 0.03)), [])         # between the thresholds
        ev = it.step(2, 3, None, self.hand(self.cup, 0.02))
        self.assertEqual([(e["type"], e["object"]) for e in ev], [("grab", "cup")])
        to = vadd(self.cup, [0.2, 0.1, 0.0])
        self.assertEqual(it.step(3, 4, None, self.hand(to, 0.04)), [])               # still closed
        ev = it.step(4, 5, None, self.hand(to, 0.05))
        self.assertEqual(ev[0]["type"], "release")
        self.assertLess(vnorm(vsub(ev[0]["p"], to)), 1e-12)

    def test_grab_needs_the_hand_at_the_object(self):
        far = vadd(self.cup, [0.3, 0.0, 0.0])
        self.assertEqual(self.it.step(0, 1, None, self.hand(far, 0.01)), [])
        # Closing in the air and then moving to the object does not grab it either.
        self.assertEqual(self.it.step(1, 2, None, self.hand(self.cup, 0.01)), [])

    def test_losing_tracking_releases(self):
        self.it.step(0, 1, None, self.hand(self.cup, 0.01))
        ev = self.it.step(1, 2, None, {"hand_right": None})
        self.assertEqual([e["type"] for e in ev], ["tracking_lost", "release"])
        ev = self.it.step(2, 3, None, self.hand(self.cup, 0.08))
        self.assertEqual([(e["type"], e["object"]) for e in ev], [("tracking_found", "hand_right")])

    def test_head_and_ipd_events(self):
        it = self.it
        self.assertEqual(it.step(0, 1, None, {}, True, 0.063), [])              # first frame: nothing to compare with
        self.assertEqual(it.step(1, 2, None, {}, True, 0.063), [])
        ev = it.step(2, 3, None, {}, False, 0.066)
        self.assertEqual([(e["type"], e.get("object"), e.get("value")) for e in ev],
                         [("tracking_lost", "head", None), ("ipd_change", None, 0.066)])
        self.assertEqual(it.step(3, 4, None, {}, False, None), [])               # unknown IPD: no event
        ev = it.step(4, 5, None, {}, True, 0.066)
        self.assertEqual([(e["type"], e["object"]) for e in ev], [("tracking_found", "head")])

    def test_controller_grab_gives_a_haptic_pulse(self):
        box = room.object_by_id(self.room, "box")["pose"]["p"]
        ev = self.it.step(0, 1, None, {"ctrl_left": {"p": box, "q": [0, 0, 0, 1], "grip": 0.9}})
        self.assertEqual([(e["type"], e.get("by")) for e in ev], [("grab", "ctrl_left"), ("haptic", "ctrl_left")])

    def test_gaze_enter_leave_and_occlusion(self):
        eye = [self.cup[0], 1.6, self.cup[2] + 1.0]
        d = vsub(self.cup, eye)
        d = vscale(d, 1 / vnorm(d))
        ev = self.it.step(0, 1, (eye, d), {})
        self.assertEqual([(e["type"], e["object"]) for e in ev], [("gaze_enter", "cup")])
        self.assertEqual(self.it.step(1, 2, (eye, d), {}), [])
        ev = self.it.step(2, 3, (eye, [0.0, 1.0, 0.0]), {})
        self.assertEqual([(e["type"], e["object"]) for e in ev], [("gaze_leave", "cup")])
        # From under the table the table top is in the way.
        below = [self.cup[0], 0.2, self.cup[2]]
        self.assertEqual(self.it.step(3, 4, (below, [0.0, 1.0, 0.0]), {}), [])


if __name__ == "__main__":
    unittest.main()
