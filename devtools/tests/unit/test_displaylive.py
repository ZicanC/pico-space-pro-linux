"""displaylive：现场取帧适配器里不需要虚拟机的那一半——证据表、transcript、运行时日志的解析，落盘图的独立解码，
三路观测拼成 capture，以及一次启动里各段的编排（用假的会话）。"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import common as C  # noqa: E402
from psl import displaylive as L  # noqa: E402
from psl import displaytest as D  # noqa: E402
from psl import evidence as E  # noqa: E402
from psl import framemark as F  # noqa: E402

EW, EH = 240, 480
# 与后端描述文件同形的配置；正则是这个测试自己的假格式（真的在 local/emu/backends/ 里）
FC = {"path": "window", "link": "bypass", "size": [2 * EW, EH], "eye_size": [EW, EH], "refresh_hz_nominal": 72,
      "mark": {"cell": 2, "origin": "tl"}, "frame_dir": "frames", "transcript": "t.txt",
      "rpc_events": [{"name": "display_on", "regex": r" svc op=ON mode=(?P<mode>\S+) fps=(?P<fps>\d+) res=(?P<res>-?\d+)"},
                     {"name": "display_off", "regex": r" svc op=OFF res=(?P<res>-?\d+)"},
                     {"name": "display_state", "regex": r" svc state to=(?P<to>\S+)"}],
      "frame_in_regex": r" frame in seq=0x(?P<seq>[0-9a-f]+) frame=(?P<frame>\d+) ",
      "runtime_mark_on_regex": r"mark: on, cell (?P<cell>\d+)",
      "runtime_mark_regex": r"mark: frame (?P<frame>\d+) bytes (?P<bytes>[0-9a-f]{16}) target (?P<w>\d+)x(?P<h>\d+)",
      "hooks": {"status": "frame status", "eyes_status": "eyes status", "split_lr": "split lr", "split_same": "split same",
                "fault_none": "fault none", "drop": "fault drop", "replay": "fault stale", "swap": "fault swap"}}
HEADER = "#seq,kind,frame_no,frame_no_src,aux_frame_no,width,height,stride,format,native_format,damage_x,damage_y," \
         "damage_w,damage_h,full,vtime_ns,vclock_ns,mode,meta_src,source,sha,file,status,note\n"


def ppm(w, h, px):
    return b"P6\n%d %d\n255\n" % (w, h) + bytes(px)


def link_frame(n, eyes="LR"):
    px = F.side_by_side([F.eyemark_image(EW, EH, e) for e in eyes], EW, EH)
    F.draw_band(px, EW * len(eyes), EH, n, "in", cell=2)
    return px


def eye_frame(n, eye, kind):
    px = F.eyemark_image(EW, EH, eye)
    F.draw_band(px, EW, EH, n, kind, cell=2)
    return px


class FrameDir:
    """一个假的 frame-dir：按模型的格式写证据表和落盘图。"""

    def __init__(self, root):
        self.root = Path(root)
        for k in ("in", "eyeL", "eyeR"):
            (self.root / k).mkdir(parents=True)
        self.lines = []
        self.count = {"in": 0, "eyeL": 0, "eyeR": 0}

    def add(self, kind, n, px, w, status="ok", sha=None, t=0):
        seq = self.count[kind]
        self.count[kind] += 1
        name = "%s/%06d-f%06d.ppm" % (kind, seq, n)
        (self.root / name).write_bytes(ppm(w, EH, px))
        self.lines.append("%d,%s,%d,pixel,-1,%d,%d,%d,RGB8,-,0,0,%d,%d,1,%d,0,bypass,pixel,console,%s,%s,%s,-\n"
                          % (seq, kind, n, w, EH, w * 3, w, EH, t or (1000 * (len(self.lines) + 1)),
                             sha or F.payload_sha256(bytes(px)), name, status))
        (self.root / "frames.csv").write_text(HEADER + "".join(self.lines))

    def good(self, n):
        self.add("in", n, link_frame(n), 2 * EW)
        self.add("eyeL", n, eye_frame(n, "L", "eyeL"), EW)
        self.add("eyeR", n, eye_frame(n, "R", "eyeR"), EW)


class TableTest(unittest.TestCase):
    def test_read_and_window(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(L.read_table(Path(d) / "frames.csv"), [])            # 没接取帧点：没有表
            fd = FrameDir(d)
            for n in (3, 4, 5):
                fd.good(n)
            fd.add("in", 6, link_frame(6), 2 * EW)                                 # 重放：帧 6 的眼输出还是帧 5 的
            fd.add("eyeL", 5, eye_frame(5, "L", "eyeL"), EW)
            fd.add("eyeR", 5, eye_frame(5, "R", "eyeR"), EW)
            fd.good(7)
            rows = L.read_table(fd.root / "frames.csv")
            self.assertEqual(len(rows), 15)
            win = L.table_window(rows, 4, 6)
            self.assertEqual([(r["kind"], r["frame_no"]) for r in win],
                             [("in", "4"), ("eyeL", "4"), ("eyeR", "4"), ("in", "5"), ("eyeL", "5"), ("eyeR", "5"),
                              ("in", "6"), ("eyeL", "5"), ("eyeR", "5")])           # 旧帧号的眼输出按位置算在帧 6 名下
            (fd.root / "frames.csv").write_text("seq,kind\n")
            with self.assertRaises(C.PslError):
                L.read_table(fd.root / "frames.csv")

    def test_decode_row_reads_the_pixels_not_the_table(self):
        with tempfile.TemporaryDirectory() as d:
            fd = FrameDir(d)
            fd.good(9)
            fd.add("eyeL", 9, eye_frame(9, "R", "eyeL"), EW)                       # 眼序对调：标记带说左，内容是右眼
            fd.add("eyeR", 10, eye_frame(9, "R", "eyeR"), EW, sha="0" * 64)        # 表里的帧号、摘要都和像素对不上
            rows = L.read_table(fd.root / "frames.csv")
            src = lambda n: F.read_ppm(fd.root / rows[0]["file"]) if n == 9 else None   # noqa: E731
            got = [L.decode_row(r, fd.root, FC, src) for r in rows]
            self.assertEqual([(g["kind"], g["seq"], g.get("eye"), g.get("eye_band"), g.get("region")) for g in got],
                             [("in", 9, None, None, None), ("eyeL", 9, "L", "L", "L"), ("eyeR", 9, "R", "R", "R"),
                              ("eyeL", 9, "R", "L", "R"), ("eyeR", 9, "R", "R", "R")])
            self.assertEqual(got[0]["content"], "LR")
            self.assertEqual(got[0]["digest"], got[0]["reported_digest"])
            self.assertEqual((got[4]["reported_seq"], got[4]["reported_digest"]), (10, "0" * 64))
            (fd.root / rows[1]["file"]).unlink()
            self.assertIn("读不了", L.decode_row(rows[1], fd.root, FC, src)["problem"])
            (fd.root / rows[2]["file"]).write_bytes(ppm(EW, EH, b"\x00" * (EW * EH * 3)))
            bad = L.decode_row(rows[2], fd.root, FC, src)
            self.assertEqual((bad["seq"], bad["eye"]), (None, None))


class ParseTest(unittest.TestCase):
    TEXT = ("# transcript\n0 S svc attach\n5 S x svc op=ON mode=bypass fps=72 res=0\n6 S svc state to=on\n"
            "9 S frame in seq=0x0 frame=4 src=pixel\n12 S frame in seq=0xa frame=14 src=pixel\n20 S x svc op=OFF res=0\n")

    def test_transcript(self):
        rpc, order = L.parse_transcript(self.TEXT, FC)
        self.assertEqual([(e["order"], e["name"]) for e in rpc],
                         [(5, "display_on"), (6, "display_state"), (20, "display_off")])
        self.assertEqual(rpc[0]["args"], {"mode": "bypass", "fps": "72", "res": "0"})
        self.assertEqual(order, {0: 9, 10: 12})
        self.assertEqual(L.parse_transcript("", FC), ([], {}))

    def test_runtime_log(self):
        log = "x mark: on, cell 8\n" + "".join("x mark: frame %d bytes %s target 3552x3840\n" % (n, F.encode(n).hex())
                                               for n in (1, 2, 3)) + "x mark: frame 4 bytes %s target 1x1\n" % ("00" * 8)
        on, aux = L.parse_runtime_log(log, FC)
        self.assertEqual(on, {"cell": "8"})
        self.assertEqual(aux, {1: 1, 2: 2, 3: 3, 4: None})                        # 字节不合规范：辅助帧号作废
        self.assertEqual(L.parse_runtime_log("nothing", FC), (None, {}))

    def test_ap_frames_keep_unsampled_frames_visible(self):
        samples = [{"seq": n, "size": [480, 480], "t_ns": n, "digest": "d%d" % n, "eyes": "LR"} for n in (3, 4, 4, 6, 7)]
        samples.insert(1, {"seq": None, "size": [480, 480], "t_ns": 0, "digest": "x", "problem": "读不出"})
        ap = L.ap_frames(samples, {4: 4, 5: 5, 6: None, 7: 7}, 4, 7)
        self.assertEqual([(f["seq"], f.get("aux_seq")) for f in ap], [(4, 4), (None, 5), (6, -1), (7, 7)])
        self.assertIn("没有拍到", ap[1]["note"])
        cap = dict(D.synthetic_capture(), ap=ap)
        self.assertEqual(D.judge(cap)[0]["status"], "FAIL")                       # 日志里的帧号不能顶替像素


class AssembleTest(unittest.TestCase):
    def capture(self, d, mutate=None, split="lr", lo=1, hi=8):
        fd = FrameDir(d)
        for n in range(lo, hi + 1):
            fd.good(n)
        if mutate:
            mutate(fd)
        rows = L.table_window(L.read_table(fd.root / "frames.csv"), lo, hi)
        cache = {}

        def src(n):
            hit = [r for r in rows if r["kind"] == "in" and r["frame_no"] == str(n)]
            return F.read_ppm(fd.root / hit[0]["file"]) if hit else None

        decoded = [L.decode_row(r, fd.root, FC, src) for r in rows]
        samples = [{"seq": n, "size": [2 * EW, EH], "t_ns": n * 10, "digest": F.payload_sha256(bytes(link_frame(n))),
                    "eyes": "LR"} for n in range(lo, hi + 1)]
        rpc = [{"order": 0, "name": "display_on", "args": {"res": "0"}}, {"order": 1, "name": "display_state", "args": {}}]
        order = {i: 10 + i for i in range(hi - lo + 1)}
        del cache
        return L.assemble(FC, split, lo, hi, samples, {n: n for n in range(lo, hi + 1)}, decoded, rpc, order, "be")

    def test_clean_chain_passes(self):
        with tempfile.TemporaryDirectory() as d:
            cap = self.capture(d)
            self.assertEqual(D.validate_capture(cap), [])
            st = D.judge(cap)
            self.assertEqual({s["status"] for s in st}, {"PASS"}, [(s["id"], s["actual"]) for s in st if s["status"] != "PASS"])
            self.assertEqual([e["name"] for e in cap["rpc"]], ["display_on"])       # 判定只看开关屏
            self.assertEqual(len(cap["source"]["rpc_all"]), 2)
            self.assertEqual(cap["model"][0]["order"], 10)
            self.assertEqual(cap["mode"]["panel_size"], [EW, EH])

    def test_model_changed_the_pixels(self):
        with tempfile.TemporaryDirectory() as d:
            def mutate(fd):
                rows = L.read_table(fd.root / "frames.csv")
                px = link_frame(3)
                px[(200 * 2 * EW + 7) * 3] ^= 0x40
                (fd.root / rows[6]["file"]).write_bytes(ppm(2 * EW, EH, px))
            st = D.judge(self.capture(d, mutate))
            ff = E.first_failure(st)
            self.assertEqual(ff["id"], "model-frames")
            self.assertIn("摘要", ff["actual"])


class FakeSession:
    """假会话：记下适配器对它做了什么，按顺序给出各段的帧号。"""
    log = []

    def __init__(self, backend, log, art, keep=False):
        self.backend, self.fc = backend, dict(FC, tap="notap" not in backend)
        self.samples, self.kept, self.guest_packages, self.dir = [], [], {"monado-pico": "1"}, Path("/nonexistent")
        self.next = 10
        self.xr_path = "window"
        FakeSession.log.append(("new", backend))

    def start(self):
        FakeSession.log.append(("start", self.backend))

    def hook(self, key):
        FakeSession.log.append(("hook", key))
        return "ok"

    def start_client(self):
        FakeSession.log.append(("client",))

    def segment(self, name, hook, keep_frame=False):
        lo, hi = self.next, self.next + L.SEGMENT_FRAMES - 1
        self.next = hi + 1
        FakeSession.log.append(("segment", name, hook, lo, hi))
        if name == "replay":
            raise L.CaptureError("等不到帧")
        return lo, hi, (lo + 2 if keep_frame else None)

    def model_rows(self, lo, hi, name, keep_no):
        FakeSession.log.append(("rows", name, keep_no))
        return []

    def finish(self):
        FakeSession.log.append(("finish",))
        return [{"order": 1, "name": "display_on", "args": {"res": "0"}}], {}, {"cell": "8"}, {}

    def say(self, text):
        pass

    def close(self):
        FakeSession.log.append(("close", self.backend))


class AdapterTest(unittest.TestCase):
    def adapter(self, d, cases, **kw):
        FakeSession.log = []
        a = L.EmuAdapter("window", log=Path(d) / "log", art=Path(d) / "art", **kw)
        a.prepare(cases)
        return a

    def test_one_boot_runs_the_segments_in_order(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(L, "Session", FakeSession), \
                mock.patch.object(L.EmuAdapter, "_session", lambda self, b: FakeSession(b, None, None)):
            a = self.adapter(d, ["chain", "frame-dropped", "eyes-swapped"])
            cap = a.capture("chain", None)
            self.assertEqual(cap["source"]["window"], [10, 17])
            self.assertEqual(cap["source"]["kept_frame"], 12)
            self.assertEqual(a.capture("frame-dropped", "drop")["source"]["hook"], "fault drop")
            self.assertEqual(a.capture("eyes-swapped", "swap")["source"]["window"], [26, 33])
            self.assertEqual(a.extra["same_capture"]["mode"]["eye_split"], "same")
            self.assertEqual(a.extra["same_capture"]["mode"]["panel_size"], FC["size"])
            steps = [x for x in FakeSession.log if x[0] in ("new", "hook", "segment", "finish", "close")]
            self.assertEqual(steps, [
                ("new", "vivian-qemu-frames"), ("hook", "split_lr"),
                ("segment", "chain", None, 10, 17),
                ("segment", "drop", "drop", 18, 25), ("hook", "fault_none"),
                ("segment", "swap", "swap", 26, 33), ("hook", "fault_none"),
                ("hook", "split_same"), ("segment", "same", None, 34, 41), ("hook", "split_lr"),
                ("finish",), ("close", "vivian-qemu-frames")])                    # 一次启动，用完就关
            with self.assertRaises(C.PslError):
                a.capture("stale-replay", "replay")                               # 没有准备的用例没有结果

    def test_failed_segment_keeps_earlier_ones_and_always_closes(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(L.EmuAdapter, "_session", lambda self, b: FakeSession(b, None, None)):
            a = self.adapter(d, ["chain", "stale-replay", "eyes-swapped"], hypotheses=False)
            self.assertEqual(a.capture("chain", None)["source"]["window"], [10, 17])
            with self.assertRaises(C.PslError) as cm:
                a.capture("stale-replay", "replay")
            self.assertIn("等不到帧", str(cm.exception))
            with self.assertRaises(C.PslError):
                a.capture("eyes-swapped", "swap")                                 # 出错之后的段没有跑
            self.assertEqual(FakeSession.log[-1], ("close", "vivian-qemu-frames"))
            self.assertEqual(sum(1 for x in FakeSession.log if x[0] == "new"), 1)   # 不重复启动

    def test_bypassing_the_model_is_a_separate_boot(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(L.EmuAdapter, "_session", lambda self, b: FakeSession(b, None, None)), \
                mock.patch.object(L, "frames_config", lambda be: {"notap_backend": "vivian-qemu-frames-notap"}), \
                mock.patch("psl.emu.load_backend", lambda n: {}):
            a = self.adapter(d, ["model-disconnected"])
            cap = a.capture("model-disconnected", "disconnect")
            self.assertEqual((cap["model"], cap["left"], cap["right"]), ([], [], []))
            self.assertEqual(cap["source"]["backend"], "vivian-qemu-frames-notap")
            self.assertEqual([x for x in FakeSession.log if x[0] == "hook"], [])   # 没有取帧点，不发 hook
            self.assertEqual(FakeSession.log[-1], ("close", "vivian-qemu-frames-notap"))

    def test_prereqs_and_paths(self):
        with self.assertRaises(C.PslError):
            L.EmuAdapter("hdmi")
        with mock.patch("psl.emu.list_backends", lambda: ["none"]):
            self.assertIn("没有后端", L.EmuAdapter("lease").prereqs()[0])
        with mock.patch.object(C, "image_exists", side_effect=[False, False, True]) as ie, \
                mock.patch.object(L.time, "sleep"):
            self.assertTrue(L._image_present("x:1"))                               # 查不到先重试
            self.assertEqual(ie.call_count, 3)
        with mock.patch.object(C, "image_exists", return_value=False), mock.patch.object(L.time, "sleep"):
            self.assertFalse(L._image_present("x:1", wait=0))
        self.assertEqual(set(L.PATHS), {"window", "lease"})
        self.assertEqual(set(L.SEGMENTS) | {L.NOTAP_CASE}, set(D.CASE_NAMES))
        self.assertGreaterEqual(L.SEGMENT_FRAMES, D.MIN_FRAMES)


if __name__ == "__main__":
    unittest.main()
