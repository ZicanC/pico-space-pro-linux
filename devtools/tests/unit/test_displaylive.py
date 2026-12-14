"""displaylive：现场取帧适配器里不需要虚拟机的那一半——证据表、transcript、运行时日志的解析，落盘图的独立解码，
三路观测拼成 capture，以及一次启动里各段的编排（用假的会话）。"""
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from psl import common as C  # noqa: E402
from psl import dfs as DFS  # noqa: E402
from psl import displaylive as L  # noqa: E402
from psl import displaytest as D  # noqa: E402
from psl import evidence as E  # noqa: E402
from psl import framemark as F  # noqa: E402
import test_dfs as TD  # noqa: E402  缩小的 DFS 几何和测试自己的“编码”“展开”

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
    gpu = "none"

    def __init__(self, backend, log, art, keep=False):
        self.backend, self.fc = backend, dict(FC, tap="notap" not in backend)
        self.samples, self.kept, self.guest_packages, self.dir = [], [], {"monado-pico": "1"}, Path("/nonexistent")
        self.next = 10
        self.xr_path = "window"
        self.runtime_meta = None                  # 真会话都有这个属性（DPU 模式才会填）
        self.model_image_id = "sha256:" + "ab" * 32
        self.guest_files = {"monado-pico-x.pkg.tar.zst": "11" * 32}
        self.kernel_sha256 = "cd" * 32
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

    def segment_model(self, name, hook, keep_frame=False):
        lo, hi, kept = self.segment(name, hook, keep_frame)
        return lo, hi, kept, {"by": "model", "lo": lo, "hi": hi, "ap_sampled": list(range(lo, hi + 1)),
                              "fault_at": lo + 1 if hook else None}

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


# ---------------------------------------------------------------- DPU 链路模式（DFS 实验格式）
LW, LH = 2 * TD.SMALL_EYE[0], TD.SMALL_EYE[1]            # 缩小几何的链路帧 2752×64
PW, PH = TD.SMALL_PANEL                                   # 每眼面板 1696×144
DFC = {"path": "window", "link": "dpu", "size": [LW, LH], "eye_size": list(TD.SMALL_EYE), "panel_size": [PW, PH],
       "refresh_hz_nominal": 90, "pattern": "dfsgrid", "mark": {"cell": 2, "origin": "bl", "panel_origin": "tl"},
       "frame_dir": "frames", "transcript": "t.txt", "rpc_events": FC["rpc_events"], "frame_in_regex": FC["frame_in_regex"],
       "hooks": {"status": "frame status", "eyes_status": "eyes status", "fault_none": "fault none", "replay": "fault stale",
                 "swap": "fault swap", "dfs_status": "eyes dfs", "replay_frame": "frame replay {path}"},
       "dfs": {"format": "实验格式", "view_rot": "right", "meta_row": "top", "eye_x": [0, TD.SMALL_EYE[0]],
               "exclude_top_rows": 2, "runtime_meta_regex": r"DFS meta: words (?P<words>[0-9a-f]{688})",
               "model_dfs_regex": r" frame dfs eye=(?P<eye>[LR]) zones=(?P<zones>\w+) issues=(?P<issues>\d+) "
                                  r"redundancy=(?P<redundancy>\d+) crc=(?P<crc>\S+)",
               "model_refuse_regex": r" frame dfs why=invalid eye=(?P<eye>[LR]) issues=(?P<issues>\d+) action=(?P<action>\w+)"}}
_HALVES = {}


def dpu_half(eye):
    """一只眼的链路图（缩小几何）：参考图盒式平均。算一次就留着。"""
    if eye not in _HALVES:
        zx, zy = TD.small_zones()
        img = DFS.Reference(eye, PW, PH, "right").image()
        _HALVES[eye] = bytes(TD.box_encode(img, PW, zx, zy)[0])
    return _HALVES[eye]


def dpu_link(n, meta=None, eyes=(0, 1)):
    """一帧 DPU 链路帧：两眼并排，首行是两份元数据，左下角是帧号标记带。"""
    ew = TD.SMALL_EYE[0]
    px = bytearray(LW * LH * 3)
    for i, eye in enumerate(eyes):
        half = dpu_half(eye)
        for y in range(LH):
            px[(y * LW + i * ew) * 3:(y * LW + (i + 1) * ew) * 3] = half[y * ew * 3:(y + 1) * ew * 3]
    meta = meta or TD.small_meta()
    for x0 in (0, ew):
        DFS.write_carrier(px, LW, x0, 0, meta)
    F.draw_band(px, LW, LH, n, "in", 2, "bl")
    return px


def dpu_panel(link, side, n, kind, meta=None):
    """模型的一只眼输出：链路帧的那一半按元数据里的分区最近邻展开，左上角画模型自己的标记带。"""
    ew = TD.SMALL_EYE[0]
    half = bytearray(ew * LH * 3)
    for y in range(LH):
        half[y * ew * 3:(y + 1) * ew * 3] = link[(y * LW + side * ew) * 3:(y * LW + (side + 1) * ew) * 3]
    m = meta or TD.small_meta()
    zx = DFS.axis_zones(m[DFS.I_TCXO:DFS.I_TCXO + 5], m[DFS.I_TCXI:DFS.I_TCXI + 5])
    zy = DFS.axis_zones(m[DFS.I_TCYO:DFS.I_TCYO + 5], m[DFS.I_TCYI:DFS.I_TCYI + 5])
    px = TD.nearest_unfold(half, ew, zx, zy)
    F.draw_band(px, PW, PH, n, kind, 2, "tl")
    return px


def background_eye(px, w, h):
    """缩小的图案里没有眼编号的黄块（图太小），测试里改看底色：蓝 = 左，红 = 右。"""
    p = ((h // 2 + 9) * w + w // 2 + 9) * 3
    return {(0, 0, 255): "L", (255, 0, 0): "R"}.get(tuple(px[p:p + 3]))


class DpuFrameDir:
    """假的 frame-dir，DPU 模式：输入帧和它的两只眼输出共用一个采集序号；眼输出那两行没有帧号（模型按 bl 回读
    自己画在 tl 的带，读不出来），和真的证据表一样。"""

    def __init__(self, root):
        self.root = Path(root)
        for k in ("in", "eyeL", "eyeR"):
            (self.root / k).mkdir(parents=True)
        self.lines, self.seq = [], 0

    def _row(self, kind, n, px, w, h, source, note):
        name = "%s/%06d-f%s.ppm" % (kind, self.seq, ("%06d" % n) if kind == "in" else "none")
        (self.root / name).write_bytes(ppm(w, h, px))
        self.lines.append("%d,%s,%d,%s,-1,%d,%d,%d,RGB8,-,0,0,%d,%d,1,%d,0,dpu,%s,%s,%s,%s,ok,%s\n"
                          % (self.seq, kind, n if kind == "in" else -1, "pixel" if kind == "in" else "none", w, h, w * 3,
                             w, h, 1000 * (len(self.lines) + 1), "pixel" if kind == "in" else "none", source,
                             F.payload_sha256(bytes(px)), name, note))
        (self.root / "frames.csv").write_text(HEADER + "".join(self.lines))

    def frame(self, n, meta=None, source="console", panel_meta=None, eyes=(0, 1), panel_n=None):
        """panel_meta：模型展开时用的分区（无效元数据时模型用开机预设）。eyes：链路帧两半各是哪只眼。"""
        link = dpu_link(n, meta, eyes)
        self._row("in", n, link, LW, LH, source, "-")
        pn = n if panel_n is None else panel_n
        self._row("eyeL", n, dpu_panel(link, 0, pn, "eyeL", panel_meta or meta), PW, PH, "backend", "magic")
        self._row("eyeR", n, dpu_panel(link, 1, pn, "eyeR", panel_meta or meta), PW, PH, "backend", "level")
        self.seq += 1
        return link


def dpu_transcript(frames):
    """模型 transcript 的假格式：开屏、每帧一行输入、每只眼一行结论。frames = [(采集序号, 帧号, zones, issues)…]"""
    out = ["5 S x svc op=ON mode=dpu fps=90 res=0\n"]
    order = 10
    for seq, n, zones, issues in frames:
        out.append("%d S frame in seq=0x%x frame=%d src=pixel kind=in\n" % (order, seq, n))
        for i, eye in enumerate("LR"):
            out.append("%d S frame dfs eye=%s zones=%s issues=%d redundancy=0 crc=aa/aa\n" % (order + 1 + i, eye, zones, issues))
            out.append("%d S frame out seq=0x%x kind=eye%s\n" % (order + 3 + i, seq, eye))
        order += 10
    return "".join(out)


class DpuDecodeTest(unittest.TestCase):
    def rows(self, fd, lo, hi):
        rows = L.table_window(L.read_table(fd.root / "frames.csv"), lo, hi)

        def src(n):
            hit = [r for r in rows if r["kind"] == "in" and r["frame_no"] == str(n)]
            return F.read_ppm(fd.root / hit[0]["file"]) if hit else None

        return rows, [L.decode_row(r, fd.root, DFC, src) for r in rows]

    def test_input_frame_gives_both_metadata_and_eye_rows_give_errors(self):
        with tempfile.TemporaryDirectory() as d:
            fd = DpuFrameDir(d)
            fd.frame(7)
            _, (fin, fl, fr) = self.rows(fd, 7, 7)
            self.assertEqual((fin["seq"], fin["reported_seq"], fin["content"], fin["size"]), (7, 7, "LR", [LW, LH]))
            self.assertEqual(fin["digest"], fin["reported_digest"])
            for eye in "LR":
                m = fin["meta"][eye]
                self.assertTrue(m["valid"], m["issues"])
                self.assertEqual(m["values"], TD.small_meta())
                self.assertEqual(m["carrier"], {"pixels": 1376, "redundancy_err": 0})
                self.assertEqual(m["zones"]["x"]["out"], TD.SMALL_X[0])
            self.assertNotIn("replay", fin)
            for f, own in ((fl, "L"), (fr, "R")):
                self.assertEqual((f["seq"], f["eye_band"], f["size"]), (7, own, [PW, PH]))   # 帧号读的是面板左上角模型画的带
                self.assertNotIn("reported_seq", f)                    # 表里没有记帧号：没有可对照的值
                self.assertEqual(f["reported_seq_missing"], "magic" if own == "L" else "level")
                self.assertIsNone(f["eye"])                             # 缩小的图案没有眼编号（真尺寸的在 test_dfs 里测）
                self.assertEqual(sorted(f["err"]), ["boundary", "centre", "periphery"])
                for c in DFS.CLASSES:
                    self.assertEqual((f["err"][c]["over_limit"], f["err"][c]["max_abs"], f["err"][c]["truncated"]),
                                     (0, 0, False), (own, c))
            # 左眼多去掉帧号标记带展开后的那一块，所以比较的像素比右眼少
            self.assertLess(sum(fl["err"][c]["pixels"] for c in DFS.CLASSES), sum(fr["err"][c]["pixels"] for c in DFS.CLASSES))

    def test_injected_frame_is_flagged_by_the_table_source(self):
        with tempfile.TemporaryDirectory() as d:
            fd = DpuFrameDir(d)
            fd.frame(900000, source="replay")
            rows, got = self.rows(fd, 900000, 900000)
            self.assertEqual(rows[0]["kind"], "in")                    # 标记带里画的是 in：不能只看 kind
            self.assertTrue(got[0]["replay"])
            self.assertNotIn("replay", got[1])

    def test_invalid_metadata_leaves_no_zones_to_compare_with(self):
        with tempfile.TemporaryDirectory() as d:
            fd = DpuFrameDir(d)
            good = TD.small_meta()
            fd.frame(900001, meta=DFS.mutate_meta(good, "end-mark"), source="replay", panel_meta=good)
            _, (fin, fl, fr) = self.rows(fd, 900001, 900001)
            self.assertFalse(fin["meta"]["L"]["valid"])
            self.assertEqual([i["id"] for i in fin["meta"]["R"]["issues"]], ["end-mark"])
            self.assertEqual((fl["err"], fr["err"]), (None, None))
            self.assertIn("输入帧的元数据无效", fl["err_note"])
            self.assertEqual(fl["seq"], 900001)

    def test_wrong_zones_are_caught_by_the_pixels(self):
        with tempfile.TemporaryDirectory() as d:
            fd = DpuFrameDir(d)
            bad = TD.small_meta()                                       # 分区左移 16 个链路像素，元数据仍然自洽
            bad[DFS.I_TCXO:DFS.I_TCXO + 4] = [64, 192, 1376, 1504]
            bad[DFS.I_TCXI:DFS.I_TCXI + 4] = [16, 80, 1264, 1328]
            DFS.set_crc(bad)
            self.assertTrue(DFS.check_meta(bad, TD.SMALL_EYE, TD.SMALL_PANEL)["valid"])
            link = dpu_link(900004)                                     # 画面是按原来的分区编码的
            for x0 in (0, TD.SMALL_EYE[0]):
                DFS.write_carrier(link, LW, x0, 0, bad)
            fd._row("in", 900004, link, LW, LH, "replay", "-")
            fd._row("eyeL", 900004, dpu_panel(link, 0, 900004, "eyeL", bad), PW, PH, "backend", "magic")
            fd._row("eyeR", 900004, dpu_panel(link, 1, 900004, "eyeR", bad), PW, PH, "backend", "level")
            _, (fin, fl, fr) = self.rows(fd, 900004, 900004)
            self.assertTrue(fin["meta"]["L"]["valid"])
            for f in (fl, fr):
                self.assertGreater(f["err"]["centre"]["over_limit"], 0)
                self.assertEqual(f["err"]["centre"]["max_abs"], 255)

    def test_missing_input_frame(self):
        with tempfile.TemporaryDirectory() as d:
            fd = DpuFrameDir(d)
            fd.frame(3)
            rows = L.read_table(fd.root / "frames.csv")
            f = L.decode_row(rows[1], fd.root, DFC, lambda n: None)
            self.assertIsNone(f["err"])
            self.assertIn("找不到这一帧的输入帧", f["err_note"])

    def test_link_metas_row_and_range(self):
        px = dpu_link(1)
        m = L.link_metas(bytes(px), LW, LH, DFC)
        self.assertEqual((m["L"]["valid"], m["R"]["valid"]), (True, True))
        bottom = dict(DFC, dfs=dict(DFC["dfs"], meta_row="bottom"))
        m = L.link_metas(bytes(px), LW, LH, bottom)                     # 配成末行：那里是帧号标记带和画面，解不出结构
        self.assertEqual((m["L"]["valid"], m["R"]["valid"]), (False, False))
        wide = dict(DFC, dfs=dict(DFC["dfs"], eye_x=[0, LW - 100]))
        m = L.link_metas(bytes(px), LW, LH, wide)
        self.assertEqual([i["id"] for i in m["R"]["issues"]], ["carrier"])
        self.assertEqual(L.content_of(bytes(px), LW, LH, DFC), "LR")
        self.assertEqual(L.content_of(bytes(dpu_link(1, eyes=(1, 0))), LW, LH, DFC), "RL")


class DpuAssembleTest(unittest.TestCase):
    def capture(self, d, extra=None, lo=1, hi=8, runtime_meta=True):
        fd = DpuFrameDir(d)
        tr = []
        for n in range(lo, hi + 1):
            tr.append((fd.seq, n, "frame", 0))
            fd.frame(n)
        injected = extra(fd, tr) if extra else None
        rpc, order = L.parse_transcript(dpu_transcript(tr), DFC)
        table = L.read_table(fd.root / "frames.csv")
        rows = L.table_window(table, lo, hi) + (L.table_window(table, injected, injected) if injected else [])

        def src(n):
            hit = [r for r in rows if r["kind"] == "in" and r["frame_no"] == str(n)]
            return F.read_ppm(fd.root / hit[0]["file"]) if hit else None

        with mock.patch.object(DFS, "panel_eye", background_eye):
            decoded = [L.decode_row(r, fd.root, DFC, src) for r in rows]
        samples = [{"seq": n, "size": [LW, LH], "t_ns": n * 10, "digest": F.payload_sha256(bytes(dpu_link(n))), "eyes": "LR"}
                   for n in range(lo, hi + 1)]
        cap = L.assemble(DFC, "lr", lo, hi, samples, {n: n for n in range(lo, hi + 1)}, decoded, rpc, order, "be-dpu")
        if runtime_meta:
            cap["source"]["runtime_meta_values"] = TD.small_meta()
        return cap

    def first_failure(self, cap):
        ff = E.first_failure(D.judge(cap))
        return ff["id"] if ff else None

    def test_clean_chain_passes_all_thirteen(self):
        with tempfile.TemporaryDirectory() as d:
            cap = self.capture(d)
            self.assertEqual(D.validate_capture(cap), [])
            self.assertEqual((cap["mode"]["link"], cap["mode"]["size"], cap["mode"]["panel_size"], cap["mode"]["eye_split"],
                              cap["mode"]["format"], cap["mode"]["refresh_hz_nominal"]),
                             ("dpu", [LW, LH], [PW, PH], "lr", "实验格式", 90))
            st = D.judge(cap)
            self.assertEqual([s["id"] for s in st], D.DPU_STAGE_IDS)
            self.assertEqual({s["status"] for s in st}, {"PASS"}, [(s["id"], s["actual"]) for s in st if s["status"] != "PASS"])
            # 模型对每只眼的结论跟着它的输入帧；判定用的 RPC 里没有这些行
            self.assertEqual(cap["model"][0]["model_dfs"],
                             {e: {"zones": "frame", "issues": "0", "redundancy": "0", "crc": "aa/aa"} for e in "LR"})
            self.assertEqual([e["name"] for e in cap["rpc"]], ["display_on"])
            self.assertFalse([e for e in cap["source"]["rpc_all"] if e["name"].startswith("dfs_")])
            self.assertEqual(cap["model"][0]["order"], 10)

    def test_model_verdict_is_required(self):
        with tempfile.TemporaryDirectory() as d:
            def drop_lines(fd, tr):
                tr.pop(3)                                               # transcript 里少了一帧的行
            self.assertEqual(self.first_failure(self.capture(d, drop_lines)), "dfs-meta")

    def test_injected_cases_fail_where_expected(self):
        good = TD.small_meta()
        for kind, expect in (("crc", "dfs-meta"), ("end-mark", "dfs-meta"), ("bounds", "dfs-meta"),
                             ("last-size", "dfs-meta")):
            with tempfile.TemporaryDirectory() as d:
                def inject(fd, tr, kind=kind):
                    tr.append((fd.seq, 900000, "preset", 1))            # 模型：元数据无效，用开机预设出图
                    fd.frame(900000, meta=DFS.mutate_meta(good, kind), source="replay", panel_meta=good)
                    return 900000
                cap = self.capture(d, inject)
                self.assertTrue(cap["model"][-1]["replay"])
                self.assertEqual(cap["model"][-1]["model_dfs"]["L"]["zones"], "preset")
                self.assertEqual(self.first_failure(cap), expect, kind)
        with tempfile.TemporaryDirectory() as d:                        # 错分区：元数据有效，模型照它展开，画面对不上
            bad = TD.small_meta()
            bad[DFS.I_TCXO:DFS.I_TCXO + 4] = [64, 192, 1376, 1504]
            bad[DFS.I_TCXI:DFS.I_TCXI + 4] = [16, 80, 1264, 1328]
            DFS.set_crc(bad)

            def inject(fd, tr):
                tr.append((fd.seq, 900004, "frame", 0))
                link = dpu_link(900004)
                for x0 in (0, TD.SMALL_EYE[0]):
                    DFS.write_carrier(link, LW, x0, 0, bad)
                fd._row("in", 900004, link, LW, LH, "replay", "-")
                fd._row("eyeL", 900004, dpu_panel(link, 0, 900004, "eyeL", bad), PW, PH, "backend", "magic")
                fd._row("eyeR", 900004, dpu_panel(link, 1, 900004, "eyeR", bad), PW, PH, "backend", "level")
                fd.seq += 1
                return 900004
            self.assertEqual(self.first_failure(self.capture(d, inject)), "error-centre")

    def test_runtime_log_is_an_independent_channel(self):
        with tempfile.TemporaryDirectory() as d:
            cap = self.capture(d)
            cap["source"]["runtime_meta_values"] = [1] * 172
            self.assertEqual(self.first_failure(cap), "dfs-meta")

    def test_swapped_halves_fail_at_the_left_panel(self):
        with tempfile.TemporaryDirectory() as d:
            def swap(fd, tr):
                # 最后一帧换成两半对调的：左面板上是右眼的画面
                fd.lines = fd.lines[:-3]
                fd.seq -= 1
                fd.frame(8, eyes=(1, 0))
            cap = self.capture(d, swap)
            self.assertEqual(cap["left"][-1]["eye"], "R")
            # AP 截屏的摘要在这个测试里是按没对调的帧算的，所以先在 model-frames 就对不上；只看面板这一段
            st = {s["id"]: s for s in D.judge(cap)}
            self.assertEqual((st["panel-left"]["status"], st["panel-right"]["status"]), ("FAIL", "FAIL"))
            self.assertIn("眼标记不是 L", st["panel-left"]["actual"])


FAKE_QMP = r"""
import json, sys, time
delay, drop = float(sys.argv[1]), sys.argv[2] == "drop"
print(json.dumps({"QMP": {"version": {}}}), flush=True)
for line in sys.stdin:
    cmd = json.loads(line)
    name = cmd["execute"]
    if name == "qom-set":
        time.sleep(delay)                                  # hook 在模型里同步执行
        print(json.dumps({"event": "SOMETHING"}), flush=True)
        if cmd["arguments"]["value"] == "bad":
            print(json.dumps({"error": {"class": "GenericError", "desc": "nope"}}), flush=True)
            continue
    if name == "qom-get" and drop:
        continue
    print(json.dumps({"return": "ok seq=7 frame=900003" if name == "qom-get" else {}}), flush=True)
"""


class HookTransportTest(unittest.TestCase):
    """hook 的回复要等到为止：模型忙的时候一条 hook 要好几秒，按固定时间等会把回复丢掉。"""

    MSGS = [{"execute": "qmp_capabilities"},
            {"execute": "qom-set", "arguments": {"path": "/m", "property": "hook", "value": "frame replay /x.ppm"}},
            {"execute": "qom-get", "arguments": {"path": "/m", "property": "hook"}}]

    def argv(self, delay, mode="reply"):
        return [sys.executable, "-c", FAKE_QMP, str(delay), mode]

    def test_slow_hook_still_gets_its_reply(self):
        import time as _time
        t0 = _time.time()
        replies, complete = L.qmp_exchange(self.argv(1.5), self.MSGS, timeout=30)
        self.assertTrue(complete)
        self.assertGreaterEqual(_time.time() - t0, 1.5)                  # 等的是回复：比原来固定的半秒长
        self.assertEqual([r.get("return") for r in replies], [{}, {}, "ok seq=7 frame=900003"])   # 问候和事件不算

    def test_missing_reply_times_out_and_is_reported(self):
        replies, complete = L.qmp_exchange(self.argv(0, "drop"), self.MSGS, timeout=1.5)
        self.assertFalse(complete)
        self.assertEqual(len(replies), 2)

    def test_error_reply(self):
        msgs = [self.MSGS[0], dict(self.MSGS[1], arguments=dict(self.MSGS[1]["arguments"], value="bad")), self.MSGS[2]]
        replies, complete = L.qmp_exchange(self.argv(0), msgs, timeout=30)
        self.assertTrue(complete)
        self.assertEqual(replies[1]["error"]["desc"], "nope")

    def test_peer_that_exits_does_not_hang(self):
        replies, complete = L.qmp_exchange([sys.executable, "-c", "pass"], self.MSGS, timeout=30)
        self.assertEqual((replies, complete), ([], False))

    def test_session_hook_uses_it(self):
        with tempfile.TemporaryDirectory() as d:
            s = object.__new__(L.Session)
            s.fc = dict(DFC, qmp_socket="/run/q.sock", model_path="/machine/peripheral/vivian")
            s.backend, s.log = "be-dpu", Path(d) / "log"
            s._home = "/nonexistent-home"
            s.emu = mock.Mock()
            # 管道由 psl.emu 给（docker exec socat，或原生实例的中继）：这里用 docker 实例的样子
            s.emu.qmp_argv.side_effect = lambda name, sock: ["docker", "exec", "-i", "psl-emu-" + name, "socat", "-",
                                                             "UNIX-CONNECT:" + sock]
            calls = []

            def fake(argv, msgs, timeout=None):
                calls.append((argv, msgs))
                return fake.result

            with mock.patch.object(L, "qmp_exchange", fake), mock.patch.object(C, "docker_config_dir"):
                fake.result = ([{"return": {}}, {"return": {}}, {"return": "ok seq=1 frame=5"}], True)
                self.assertEqual(s.hook("replay_frame", path="/emu/x.ppm"), "ok seq=1 frame=5")
                argv, msgs = calls[0]
                self.assertEqual(argv, ["docker", "exec", "-i", "psl-emu-displaytest", "socat", "-",
                                        "UNIX-CONNECT:/run/q.sock"])
                self.assertEqual(msgs[1]["arguments"], {"path": "/machine/peripheral/vivian", "property": "hook",
                                                        "value": "frame replay /emu/x.ppm"})
                fake.result = ([{"return": {}}, {"return": {}}], False)              # 回复没有等齐：不当成功
                with self.assertRaises(L.CaptureError) as cm:
                    s.hook("status")
                self.assertIn("没有回复", str(cm.exception))
                fake.result = ([{"return": {}}, {"error": {"desc": "no such property"}}, {"return": "ok"}], True)
                with self.assertRaises(L.CaptureError) as cm:
                    s.hook("status")
                self.assertIn("no such property", str(cm.exception))
                fake.result = ([{"return": {}}, {"return": {}}, {"return": "err unknown"}], True)
                with self.assertRaises(L.CaptureError):
                    s.hook("status")
                with self.assertRaises(L.CaptureError):
                    s.hook("no-such-hook")
            self.assertIn("hook frame status", (Path(d) / "log").read_text())


class MrTranscriptTest(unittest.TestCase):
    """MR：transcript 里模型对每帧每眼的记录、时钟和断流事件的解析，以及按先后排出的时间线。"""

    MRFC = dict(FC, link="mr", size=[4 * EW, EH], panel_size=[EW, EH], mr={
        "stall": 5, "hz": 72, "min_frames": 4,
        "cam_regex": r" frame cam eye=(?P<eye>[LR]) cam=(?P<cam>\d+) camframe=(?P<camframe>-?\d+) expose=(?P<expose>-?\d+) display=(?P<display>-?\d+)",
        "mr_regex": r" frame mr eye=(?P<eye>[LR]) cam=(?P<cam>\S+) inject=(?P<inject>\S+) clip=(?P<clip>\d+) alphadis=(?P<alphadis>\d+)",
        "stalled_regex": r" frame cam why=stalled eye=(?P<eye>[LR]) cam=(?P<cam>\d+) held=(?P<held>-?\d+)",
        "recovered_regex": r" frame cam recovered eye=(?P<eye>[LR]) cam=(?P<cam>\d+) camframe=(?P<camframe>-?\d+)",
        "clock_regex": r" frame clock hz=(?P<hz>\d+) interval=(?P<interval>\d+) t=(?P<t>-?\d+)",
        "svc_reset_regex": r" frame svc-reset n=(?P<n>\d+) hz=(?P<hz>\d+)",
        "abnormal_regex": r" svc report msg=CAMERA_ABNORMAL"})
    FC2 = dict(MRFC, rpc_events=FC["rpc_events"] + [{"name": "display_report", "regex": r" svc report msg=(?P<msg>\S+)"}])
    TEXT = ("5 S x svc op=ON mode=bypass fps=72 res=0\n"
            "10 S frame in seq=0x0 frame=3 src=pixel\n11 S frame cam eye=L cam=0 camframe=1 expose=0 display=27777778\n"
            "12 S frame mr eye=L cam=dir inject=off clip=0 alphadis=0\n13 S frame cam eye=R cam=1 camframe=2 expose=0 display=27777778\n"
            "20 S frame clock hz=90 interval=11111111 t=27777778\n"
            "30 S frame in seq=0x1 frame=4 src=pixel\n31 X frame cam why=stalled eye=L cam=0 held=1 frames=5\n"
            "32 S x svc report msg=CAMERA_ABNORMAL\n33 S frame cam recovered eye=R cam=1 camframe=4\n"
            "40 S frame svc-reset n=1 hz=90\n50 S frame in seq=0x2 frame=5 src=pixel\n")

    def test_events_and_timeline(self):
        import test_mr
        from psl import mr as MR
        rpc, order = L.parse_transcript(self.TEXT, self.FC2)
        names = [e["name"] for e in rpc]
        self.assertEqual(names, ["display_on", "mr_cam", "mr_blend", "mr_cam", "mr_clock", "mr_stalled", "mr_abnormal",
                                 "mr_recovered", "mr_svc_reset"])                 # 相机异常不被通用的“上报”正则抢走
        self.assertEqual([e.get("table_seq") for e in rpc if e["name"].startswith("mr_")], [0, 0, 0, 0, 1, 1, 1, 1])
        self.assertEqual(order, {0: 10, 1: 30, 2: 50})
        rows = [{"kind": "in", "status": "ok", "seq": str(i), "frame_no": str(n), "frame_no_src": "pixel"}
                for i, n in enumerate((3, 4, 5))]
        with tempfile.TemporaryDirectory() as d:
            cam = MR.Camera(test_mr.make_camera(d))
            tl, events, reports = L.mr_timeline(rows, self.TEXT, self.FC2, cam)
            iv72, iv90 = MR.INTERVAL_NS[72], MR.INTERVAL_NS[90]
            # 帧 3 在 2 × 间隔；切到 90 Hz 后的帧 4 只加一个新间隔；复位后的帧 5 在 (5 − 1) × 新间隔
            self.assertEqual([(tl[q]["frame_no"], tl[q]["t"], tl[q]["hz"]) for q in (0, 1, 2)],
                             [(3, 2 * iv72, 72), (4, 2 * iv72 + iv90, 90), (5, 4 * iv90, 90)])
            self.assertEqual(reports[0]["L"]["mr_cam"]["camframe"], "1")
            self.assertEqual(sorted(reports[1]), ["L", "R"])
            self.assertEqual(reports[1]["L"]["mr_stalled"]["held"], "1")
            # 拼成采集结果：判定用的 RPC 里没有 MR 的记录，模式里写明格式和每段的帧数
            cap = L.assemble(self.FC2, "lr", 3, 5, [], {}, [], rpc, order, "be-mr")
            self.assertEqual((cap["mode"]["link"], cap["mode"]["format"], cap["mode"]["min_frames"], cap["mode"]["panel_size"]),
                             ("mr", "实验格式", 4, [EW, EH]))
            self.assertEqual([e["name"] for e in cap["rpc"]], ["display_on"])
            self.assertFalse([e for e in cap["source"]["rpc_all"] if e["name"].startswith("mr_")])


class DpuSessionTest(unittest.TestCase):
    """Session 里不需要虚拟机的两个动作：造注入帧、参考解码器不在时的说明。"""

    def session(self, d):
        s = object.__new__(L.Session)
        s.dir, s.art, s.fc, s.backend, s.be = Path(d), Path(d) / "art", DFC, "be-dpu", {"qemu_image": "x:1"}
        s.emu = mock.Mock(CT_STATE="/emu")
        s.emu.qemu_path.side_effect = lambda name, path: path          # docker 实例：容器内路径原样
        s.emu.instance_runner.return_value = "docker"
        s.sent = []

        def hook(key, **fmt):
            path = Path(d) / Path(fmt["path"]).name
            s.sent.append((key, fmt["path"], F.read_ppm(path)))
            return "ok seq=9 frame=%d" % F.decode_band(s.sent[-1][2][2], LW, LH, 2, "bl")["frame_no"]

        s.hook, s.say, s.write = hook, lambda text: None, lambda text: None
        s.dumps = []
        s.set_dump = s.dumps.append                                    # 注入的那一帧前后开、关落盘
        return s

    def test_inject_rewrites_only_the_metadata_and_the_band(self):
        with tempfile.TemporaryDirectory() as d:
            s = self.session(d)
            base = dpu_link(17)
            (Path(d) / "inject-base.ppm").write_bytes(ppm(LW, LH, base))
            no, reply = s.inject("meta-bounds", "bounds", 900002)
            self.assertEqual((no, reply), (900002, "ok seq=9 frame=900002"))
            self.assertEqual(s.dumps, [True, False])
            key, path, (w, h, px) = s.sent[0]
            self.assertEqual((key, path, w, h), ("replay_frame", "/emu/inject-meta-bounds.ppm", LW, LH))
            self.assertFalse((Path(d) / "inject-meta-bounds.ppm").exists())          # 交给模型之后就删
            want = DFS.mutate_meta(TD.small_meta(), "bounds")
            metas = L.link_metas(px, w, h, DFC)
            self.assertEqual((metas["L"]["values"], metas["R"]["values"]), (want, want))
            self.assertIn("monotonic", [i["id"] for i in metas["L"]["issues"]])
            self.assertEqual(F.decode_band(px, w, h, 2, "bl"), dict(F.decode_band(px, w, h, 2, "bl"), frame_no=900002, kind="in"))
            # 别的像素没有动：首行（元数据）和左下角 128×2 的标记带之外逐字节相同
            for y in range(1, LH - 2):
                self.assertEqual(px[y * LW * 3:(y + 1) * LW * 3], bytes(base[y * LW * 3:(y + 1) * LW * 3]), y)
            for y in (LH - 2, LH - 1):
                self.assertEqual(px[(y * LW + 128) * 3:(y + 1) * LW * 3], bytes(base[(y * LW + 128) * 3:(y + 1) * LW * 3]))

    def test_inject_needs_a_valid_base(self):
        with tempfile.TemporaryDirectory() as d:
            s = self.session(d)
            with self.assertRaises(L.CaptureError) as cm:
                s.inject("meta-bad-crc", "crc", 900000)
            self.assertIn("没有可注入的底图", str(cm.exception))
            bad = dpu_link(17, meta=DFS.mutate_meta(TD.small_meta(), "crc"))
            (Path(d) / "inject-base.ppm").write_bytes(ppm(LW, LH, bad))
            with self.assertRaises(L.CaptureError) as cm:
                s.inject("meta-bad-crc", "crc", 900000)
            self.assertIn("本来就无效", str(cm.exception))
            self.assertEqual(s.sent, [])

    def test_container_image_is_the_one_actually_running(self):
        with tempfile.TemporaryDirectory() as d:
            s = self.session(d)
            s.emu.container_name.return_value = "psl-emu-displaytest"
            s.emu.load_state.return_value = {"image_id": "sha256:from-state"}
            ok = mock.Mock(returncode=0, stdout="sha256:from-container\n")
            with mock.patch.object(C, "docker", return_value=ok) as dk:
                self.assertEqual(s._container_image(), "sha256:from-container")
                self.assertEqual(dk.call_args[0][:4], ("container", "inspect", "--format", "{{.Image}}"))
            with mock.patch.object(C, "docker", return_value=mock.Mock(returncode=1, stdout="")):
                self.assertEqual(s._container_image(), "sha256:from-state")       # 查不到容器：退回启动时记下的
            s.emu.load_state.return_value = {}
            with mock.patch.object(C, "docker", side_effect=C.PslError("docker 不在")):
                self.assertIsNone(s._container_image())

    def test_package_pin_directory(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "WORK", Path(d)):
            s = self.session(d)
            (Path(d) / "repo").mkdir()
            for n in ("monado-pico-25.1.0-12-aarch64.pkg.tar.zst", "psl-compositor-0.1.0-5-aarch64.pkg.tar.zst",
                      "psl-compositor-tests-0.1.0-7-aarch64.pkg.tar.zst"):
                (Path(d) / "repo" / n).write_text("new")
            (Path(d) / "repo" / "monado-pico.current").write_text("monado-pico-25.1.0-12-aarch64.pkg.tar.zst\n")
            pin = Path(d) / "pin"
            pin.mkdir()
            (pin / "monado-pico-25.1.0-11-aarch64.pkg.tar.zst").write_text("pinned")
            (pin / "psl-compositor-tests-0.1.0-6-aarch64.pkg.tar.zst").write_text("pinned")
            with mock.patch.dict(L.os.environ, {L.PACKAGE_PIN_ENV: str(pin)}):
                self.assertEqual(s._package("repo/monado-pico.current").name, "monado-pico-25.1.0-11-aarch64.pkg.tar.zst")
                # psl-compositor 不会被 psl-compositor-tests 的固定包顶替
                self.assertEqual(s._package("repo/psl-compositor-0.1.0-5-aarch64.pkg.tar.zst").parent.name, "repo")
                self.assertEqual(s._package("repo/psl-compositor-tests-*.pkg.tar.zst").parent.name, "pin")
            with mock.patch.dict(L.os.environ, {L.PACKAGE_PIN_ENV: ""}):
                self.assertEqual(s._package("repo/monado-pico.current").name, "monado-pico-25.1.0-12-aarch64.pkg.tar.zst")
            # psl-gpu-venus 是 .pkg.tar.xz：固定目录同样认（.sig 不算）
            (Path(d) / "repo" / "psl-gpu-venus-26.3.1-1-aarch64.pkg.tar.xz").write_text("new")
            (pin / "psl-gpu-venus-26.3.1-1-aarch64.pkg.tar.xz").write_text("pinned")
            (pin / "psl-gpu-venus-26.3.1-1-aarch64.pkg.tar.xz.sig").write_text("sig")
            with mock.patch.dict(L.os.environ, {L.PACKAGE_PIN_ENV: str(pin)}):
                self.assertEqual(s._package("repo/psl-gpu-venus-*.pkg.tar.xz"), pin / "psl-gpu-venus-26.3.1-1-aarch64.pkg.tar.xz")

    def test_error_text_has_no_host_paths(self):
        # 证据记录不收家目录路径（evidence.validate）：参考解码器读不到输出时的说明只留文件名
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "share" / "refdec" / "L.ppm"
            try:
                p.open("rb")
            except OSError as ex:
                got = L._no_paths(ex, "L.ppm")
            self.assertNotIn(d, got)
            self.assertTrue(got.startswith("L.ppm："), got)
            self.assertEqual(L._no_paths(ValueError("坏的 PPM 头"), "R.ppm"), "R.ppm：坏的 PPM 头")

    def test_reference_decoder_absent_is_reported_not_passed(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "WORK", Path(d)):
            s = self.session(d)
            got = s.reference_decode({"source": {"kept_frame": 5}})
            self.assertEqual(got["ran"], False)
            self.assertIn("没有参考解码器", got["why"])
            fc = dict(DFC, dfs=dict(DFC["dfs"], reference_decoder={"binary": "bin/dec", "params": "p/x.params"}))
            s.fc = fc
            for rel in ("bin/dec", "p/x.params"):
                (Path(d) / rel).parent.mkdir(parents=True, exist_ok=True)
                (Path(d) / rel).write_text("x")
            got = s.reference_decode({"source": {"kept_frame": None}})
            self.assertEqual((got["ran"], got["why"]), (False, "正向用例没有留下输入帧"))


class FakeDpuSession(FakeSession):
    def __init__(self, backend, log, art, keep=False):
        super().__init__(backend, log, art, keep)
        self.fc = dict(DFC)
        self.runtime_meta = TD.small_meta()

    def hook(self, key, **fmt):
        FakeSession.log.append(("hook", key))
        return "ok"

    def segment(self, name, hook, keep_frame=False):
        lo, hi = self.next, self.next + L.SEGMENT_FRAMES - 1
        self.next = hi + 1
        FakeSession.log.append(("segment", name, hook, lo, hi))
        return lo, hi, (lo + 2 if keep_frame else None)

    def segment_model(self, name, hook, keep_frame=False):
        lo, hi, kept = self.segment(name, hook, keep_frame)
        return lo, hi, kept, {"by": "model", "lo": lo, "hi": hi, "ap_sampled": list(range(lo, hi + 1)),
                              "fault_at": lo + 1 if hook else None}

    def model_rows(self, lo, hi, name, keep_no):
        FakeSession.log.append(("rows", name, keep_no))
        return [{"kind": "in", "seq": lo, "table_seq": lo, "size": [LW, LH], "t_ns": 1, "replay": lo >= L.INJECT_BASE}]

    def inject(self, case, kind, frame_no):
        FakeSession.log.append(("inject", case, kind, frame_no))
        return frame_no, "ok seq=1 frame=%d" % frame_no

    def wait_rows(self, frame_no, timeout=60.0):
        FakeSession.log.append(("wait", frame_no))

    def reference_decode(self, cap):
        FakeSession.log.append(("refdec", cap["source"]["kept_frame"]))
        return {"ran": True, "exit": 0}


class DpuAdapterTest(unittest.TestCase):
    def adapter(self, d, cases, path="window"):
        FakeSession.log = []
        a = L.EmuAdapter(path, log=Path(d) / "log", art=Path(d) / "art", link="dpu")
        a.prepare(cases)
        return a

    def test_backends(self):
        self.assertEqual(L.BACKENDS, {("bypass", "window"): "vivian-qemu-frames", ("bypass", "lease"): "vivian-qemu-frames-lease",
                                      ("dpu", "window"): "vivian-qemu-frames-dpu",
                                      ("dpu", "lease"): "vivian-qemu-frames-dpu-lease",
                                      ("mr", "window"): "vivian-qemu-frames-mr", ("mr", "lease"): "vivian-qemu-frames-mr-lease",
                                      ("mr-dpu", "window"): "vivian-qemu-frames-mr-dpu",
                                      ("mr-dpu", "lease"): "vivian-qemu-frames-mr-dpu-lease"})
        self.assertEqual(set(L.MR_LIVE) | set(L.MR_REPLAY), {c[0] for c in D.MR_CASES})
        self.assertEqual({v[0] for v in L.MR_REPLAY.values()},
                         {"vivian-qemu-frames-mr-inject-alpha", "vivian-qemu-frames-mr-inject-stale",
                          "vivian-qemu-frames-mr-inject-norecover"} | {"vivian-qemu-frames-mr-" + st for st in L.MR.SCREEN_STAGES})
        a = L.EmuAdapter("lease", link="mr-dpu")                                     # DPU 的 MR 帧：流程按 MR 走，后端不同
        self.assertEqual((a.link, a.backend), ("mr", "vivian-qemu-frames-mr-dpu-lease"))
        from psl import emu
        for name in sorted({v[0] for v in L.MR_REPLAY.values()} | {v for k, v in L.BACKENDS.items() if k[0].startswith("mr")}):
            be = emu.load_backend(name)
            fc = L.frames_config(be)
            mr = fc["mr"]
            self.assertEqual((fc["link"], mr["stall"], mr["camera_t0_ns"], mr["camera_drop_ns"]),
                             ("mr", 3, 1385888900, [169666668, 225222224, 280777780]), name)
            self.assertIn("frame-mr-stall=3", be["qemu_args"][1], name)
            if mr.get("replay") in L.MR.SCREEN_STAGES:
                self.assertIn("frame-screen-%s={state}/mr-%s.json" % (mr["replay"], mr["replay"]), be["qemu_args"][1])
            if mr.get("dpu"):
                self.assertEqual((fc["size"], fc["eye_size"], fc["panel_size"], mr["hz"], fc["session_conf"]["set"]),
                                 ([8320, 2176], [2080, 2176], [3552, 3840], 90, {"PROFILE": "hmd-dpu-mr"}))
                self.assertIn("frame-mode=dpu", be["qemu_args"][1])
                self.assertIn("frame-mr-hz=90", be["qemu_args"][1])
        self.assertEqual(L.EmuAdapter("lease", link="dpu").backend, "vivian-qemu-frames-dpu-lease")
        self.assertEqual(L.EmuAdapter("lease").backend, L.PATHS["lease"])            # 不带 link：bypass 的后端不变
        self.assertEqual(L.EmuAdapter("window").backend, L.PATHS["window"])
        self.assertFalse(L.EmuAdapter("window", link="dpu").hypotheses)
        self.assertTrue(L.EmuAdapter("window").hypotheses)
        with self.assertRaises(C.PslError):
            L.EmuAdapter("window", link="hdmi")

    def test_eye_rows_hang_on_the_input_before_them(self):
        # 第 1 帧没有出图（还没有相机记录可投）：眼输出自己的计数比输入帧的采集序号小 1
        rows = [{"seq": "0", "kind": "in", "frame_no": "1"},
                {"seq": "1", "kind": "in", "frame_no": "2"}, {"seq": "0", "kind": "eyeL", "frame_no": "2", "file": "eyeL/000000-f000002.ppm"},
                {"seq": "0", "kind": "eyeR", "frame_no": "2"},
                {"seq": "2", "kind": "in", "frame_no": "3"}, {"seq": "1", "kind": "eyeL", "frame_no": "3"},
                {"seq": "1", "kind": "eyeR", "frame_no": "3"}]
        got = L.mr_table(rows)
        self.assertEqual([(r["seq"], r["kind"], r.get("out_seq")) for r in got],
                         [("0", "in", None), ("1", "in", None), ("1", "eyeL", "0"), ("1", "eyeR", "0"),
                          ("2", "in", None), ("2", "eyeL", "1"), ("2", "eyeR", "1")])
        self.assertEqual(got[2]["file"], "eyeL/000000-f000002.ppm")                  # 文件名不动
        self.assertEqual(rows[2]["seq"], "0")                                        # 原来的行不改
        self.assertEqual(L.mr_table([{"seq": "5", "kind": "eyeL"}])[0]["seq"], "5")   # 前面没有输入帧：原样

    def test_output_mode_switch_and_pattern_change(self):
        """刷新率切换时合成器一侧：模式表里没有同尺寸 90 Hz 时尝试自定义；多图层用例换的是客户端的图案。"""
        class S:
            def __init__(self, fc, outs):
                self.fc, self.outs, self.calls = fc, outs, []

            def outputs(self):
                return self.outs

            output_mode = L.Session.output_mode

            def set_output_mode(self, name, w, h, hz, custom):
                self.calls.append((name, w, h, hz, custom))
                self.outs[name]["current"] = [w, h, hz * 1000]
                return {"request": "x", "rc": 0, "reply": "", "after": self.outs[name]}

        a = L.EmuAdapter("window", link="mr")
        fc = {"size": [7104, 3840], "path": "window"}
        only72 = {"Virtual-1": {"current": [7104, 3840, 72000], "modes": [(3552, 3840, 72000), (7104, 3840, 72000), (8320, 2176, 90000)]}}
        s = S(fc, only72)
        r = a._mr_output_switch(s)
        self.assertEqual((r["switched"], s.calls), (True, [("Virtual-1", 7104, 3840, 90, True)]))
        only72["Virtual-1"]["current"] = [7104, 3840, 72000]
        s.set_output_mode = lambda *a, **kw: {"rc": 0, "reply": "ok", "after": only72["Virtual-1"]}
        r = a._mr_output_switch(s)
        self.assertTrue(r["unavailable"])
        self.assertFalse(r["switched"])
        both = {"Virtual-1": {"current": [7104, 3840, 72000], "modes": [(7104, 3840, 72000), (7104, 3840, 90001)]}}
        s = S(fc, both)
        r = a._mr_output_switch(s)
        self.assertEqual((r["switched"], s.calls), (True, [("Virtual-1", 7104, 3840, 90, False)]))
        s = S(fc, {"HEADLESS-1": {"current": [1920, 1080, 60000], "modes": []}})
        self.assertIn("没有现在是 7104x3840 的", a._mr_output_switch(s)["why"])
        s = S(fc, {"problem": "swaymsg 没有给出输出列表（退出码 1）：Unable to connect"})      # 问不到：原因照实写
        self.assertIn("Unable to connect", a._mr_output_switch(s)["why"])
        self.assertTrue(a._mr_output_switch(s)["problem"])
        s = S(dict(fc, path="lease"), only72)
        r = a._mr_output_switch(s)
        self.assertEqual((r["switched"], s.calls), (False, []))
        self.assertIn("租约路径", r["why"])
        # 换图案：客户端的命令行和之后比画面用的图案一起换
        obj = SimpleNamespace(fc={"client": ["psl-xr-bars", "--pattern", "mr"], "mr": {"pattern": "mr", "stall": 3}})
        L.Session.set_pattern(obj, "mrquads")
        self.assertEqual((obj.fc["client"], obj.fc["mr"]), (["psl-xr-bars", "--pattern", "mrquads"], {"pattern": "mrquads", "stall": 3}))
        obj = SimpleNamespace(fc={"client": ["psl-xr-bars", "--pattern", "mr"], "mr": {"stall": 3}})
        L.Session.set_pattern(obj, "mrquads")
        self.assertEqual(obj.fc["client"], ["psl-xr-bars", "--pattern", "mrquads"])

    def test_one_boot_segments_then_injections(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(L.EmuAdapter, "_session", lambda self, b: FakeDpuSession(b, None, None)):
            names = [c[0] for c in D.DPU_CASES]
            a = self.adapter(d, names, path="lease")
            cap = a.capture("chain", None)
            self.assertEqual((cap["source"]["window"], cap["source"]["kept_frame"], cap["mode"]["link"]), ([10, 17], 12, "dpu"))
            self.assertEqual(cap["source"]["runtime_meta_values"], TD.small_meta())
            steps = [x for x in FakeSession.log if x[0] in ("new", "hook", "segment", "inject", "wait", "finish", "refdec", "close")]
            self.assertEqual(steps, [
                ("new", "vivian-qemu-frames-dpu-lease"),                             # 没有 split_lr 这个 hook：不发
                ("segment", "chain", None, 10, 17),
                ("segment", "replay", "replay", 18, 25), ("hook", "fault_none"),
                ("segment", "swap", "swap", 26, 33), ("hook", "fault_none"),
                ("inject", "meta-bad-crc", "crc", 900000), ("wait", 900000),
                ("inject", "meta-no-end-mark", "end-mark", 900001), ("wait", 900001),
                ("inject", "meta-bounds", "bounds", 900002), ("wait", 900002),
                ("inject", "meta-last-size", "last-size", 900003), ("wait", 900003),
                ("inject", "zones-wrong", "zones", 900004), ("wait", 900004),
                ("finish",), ("refdec", 12), ("close", "vivian-qemu-frames-dpu-lease")])   # 不另采“两眼同图”那一段
            self.assertEqual(a.extra["reference_decoder"], {"ran": True, "exit": 0})
            self.assertNotIn("same_capture", a.extra)
            self.assertEqual((a.extra["link"], a.extra["backend"]), ("dpu", "vivian-qemu-frames-dpu-lease"))
            self.assertEqual(a.extra["model_image_id"], "sha256:" + "ab" * 32)        # 实际跑的镜像号交给证据记录
            self.assertEqual(a.extra["guest_files"], {"monado-pico-x.pkg.tar.zst": "11" * 32})
            self.assertEqual(a.extra["kernel_image_sha256"], "cd" * 32)
            inj = a.capture("zones-wrong", "inject:zones")
            # 注入用例的采集 = 正向用例那一段 + 注入的一帧
            self.assertEqual(inj["source"]["window"], [10, 17])
            self.assertEqual((inj["source"]["injected_frame"], inj["source"]["fault"]), (900004, "inject:zones"))
            self.assertEqual([f["seq"] for f in inj["model"]], [10, 900004])
            self.assertIn("frame replay <文件>", inj["source"]["hook"])
            self.assertEqual(a.capture("stale-replay", "replay")["source"]["window"], [18, 25])
            self.assertEqual(sum(1 for x in FakeSession.log if x[0] == "new"), 1)       # 一次启动

    def test_gaze_variant_changes_only_the_runtime_environment(self):
        self.assertEqual(L.parse_gaze("0.4,-0.25"), (0.4, -0.25))
        for bad in ("", "0.4", "1.5,0", "a,b", "0,0,0", None):
            self.assertIsNone(L.parse_gaze(bad), bad)
        with self.assertRaises(C.PslError):
            L.EmuAdapter("window", gaze="0.1,0.1")                                 # bypass 没有分区
        with self.assertRaises(C.PslError):
            L.EmuAdapter("window", link="dpu", gaze="2,0")
        made = []

        def session(self, b):
            made.append(FakeDpuSession(b, None, None))
            made[-1].fc["runtime_env"] = {"PICO_SWAN_DFS": "1"}
            return made[-1]

        with tempfile.TemporaryDirectory() as d, mock.patch.object(L.EmuAdapter, "_session", session):
            FakeSession.log = []
            a = L.EmuAdapter("window", log=Path(d) / "log", art=Path(d) / "art", link="dpu", gaze="0.4,-0.25")
            a.prepare(["chain"])
            cap = a.capture("chain", None)
            self.assertEqual(made[0].fc["runtime_env"], {"PICO_SWAN_DFS": "1", "PICO_SWAN_DFS_GAZE": "0.4,-0.25"})
            self.assertEqual(cap["mode"]["dfs_gaze"], "0.4,-0.25")
            self.assertNotIn("PICO_SWAN_DFS_GAZE", DFC.get("runtime_env") or {})     # 不改共用的配置
            FakeSession.log = []
            a = L.EmuAdapter("window", log=Path(d) / "log", art=Path(d) / "art", link="dpu")
            a.prepare(["chain"])
            self.assertNotIn("dfs_gaze", a.capture("chain", None)["mode"])           # 不给：居中，记录里没有这一项
            self.assertEqual(made[1].fc["runtime_env"], {"PICO_SWAN_DFS": "1"})

    def test_injection_alone_still_runs_the_chain_segment_first(self):
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(L.EmuAdapter, "_session", lambda self, b: FakeDpuSession(b, None, None)):
            a = self.adapter(d, ["meta-bounds"])
            cap = a.capture("meta-bounds", "inject:bounds")
            self.assertEqual(cap["source"]["window"], [10, 17])
            self.assertEqual([x for x in FakeSession.log if x[0] in ("segment", "inject")],
                             [("segment", "chain", None, 10, 17), ("inject", "meta-bounds", "bounds", 900000)])


if __name__ == "__main__":
    unittest.main()


class AccelTest(unittest.TestCase):
    """原生运行方式下 displaytest 默认用 TCG：AP 侧的截屏采样要跟得上出帧。"""

    def test_accel_args(self):
        e = mock.Mock(ACCEL_ENV="PSL_EMU_ACCEL")
        env = {k: v for k, v in os.environ.items() if k != "PSL_EMU_ACCEL"}
        with mock.patch.dict(os.environ, env, clear=True):
            e.default_runner.return_value = "native"
            self.assertEqual(L.accel_args(e), ["--accel", "tcg"])
            e.default_runner.return_value = "docker"
            self.assertEqual(L.accel_args(e), [])
        with mock.patch.dict(os.environ, dict(env, PSL_EMU_ACCEL="hvf"), clear=True):
            e.default_runner.return_value = "native"
            self.assertEqual(L.accel_args(e), [])


# ---------------------------------------------------------------- --gpu（M5.10）
GPU_FC = {"name": "venus", "icd": "/usr/share/psl-venus/psl_venus_icd.json",
          "driver_lib": "/usr/lib/psl-venus/libvulkan_virtio.so", "device_tool": "/usr/lib/psl-venus/psl-venus-device",
          "device_regex": r"^Virtio-GPU Venus \(Apple ", "forbid_libs": ["libvulkan_lvp.so"], "host_files": []}
GOOD_GPU_OUT = ("monado /usr/lib/libvulkan.so.1.4.363\nmonado /usr/lib/psl-venus/libvulkan_virtio.so\n"
                "client /usr/lib/libvulkan.so.1.4.363\nclient /usr/lib/psl-venus/libvulkan_virtio.so\nlibsha " + "ef" * 32 + "\n"
                'device index=0 name="Virtio-GPU Venus (Apple M4)" driverID=22 driver="venus" info="Mesa 26.3.1" type=1\n')


def gpu_session(out, gpu="venus", fc=None):
    s = object.__new__(L.Session)
    s.backend, s.gpu, s.gpu_check = "vivian-qemu-frames-venus", gpu, None
    s.fc = dict(FC, gpu=dict(GPU_FC)) if fc is None else fc
    s.sh = mock.Mock(return_value=(0, out))
    s.write = mock.Mock()
    s.say = mock.Mock()
    return s


class GpuTest(unittest.TestCase):
    def test_default_is_the_old_backend(self):
        self.assertEqual(L.EmuAdapter("window").backend, "vivian-qemu-frames")
        self.assertEqual(L.EmuAdapter("lease").extra["gpu"], "none")

    def test_venus_maps_to_the_suffixed_backend_and_never_falls_back(self):
        with self.assertRaises(C.PslError):
            L.EmuAdapter("window", gpu="opengl")
        with mock.patch("psl.emu.list_backends", lambda: ["vivian-qemu-frames"]):
            with self.assertRaises(C.PslError) as cm:
                L.EmuAdapter("window", gpu="venus")
            self.assertIn("vivian-qemu-frames-venus", str(cm.exception))
            self.assertIn("不回退", str(cm.exception))
        with mock.patch("psl.emu.list_backends", lambda: ["vivian-qemu-frames-lease-venus"]), \
                mock.patch("psl.emu.load_backend", lambda n: {"selftest": {"frames": {"gpu": {"name": "venus"}}}}):
            a = L.EmuAdapter("lease", gpu="venus")
            self.assertEqual((a.backend, a.gpu, a.extra["gpu"]), ("vivian-qemu-frames-lease-venus", "venus", "venus"))
        with mock.patch("psl.emu.list_backends", lambda: ["vivian-qemu-frames-venus"]), \
                mock.patch("psl.emu.load_backend", lambda n: {"selftest": {"frames": {}}}):
            with self.assertRaises(C.PslError):                    # 后端没声明自己是 venus 的：不认
                L.EmuAdapter("window", gpu="venus")

    def test_device_check_passes_only_for_the_selected_gpu(self):
        s = gpu_session(GOOD_GPU_OUT)
        r = s.check_gpu()
        self.assertTrue(r["ok"])
        self.assertEqual(r["driver_lib_sha256"], "ef" * 32)
        self.assertEqual(s.gpu_check, r)
        cmd = s.sh.call_args[0][0]
        self.assertIn("VK_DRIVER_FILES=/usr/share/psl-venus/psl_venus_icd.json /usr/lib/psl-venus/psl-venus-device", cmd)
        self.assertIn("monado-service", cmd)
        self.assertIn("psl-displaytest.service", cmd)

    def test_cpu_fallback_is_a_failure(self):
        llvmpipe = GOOD_GPU_OUT.replace("Virtio-GPU Venus (Apple M4)", "llvmpipe (LLVM 23.1.5, 128 bits)")
        for out, why in [(llvmpipe, "llvmpipe"),
                         (GOOD_GPU_OUT + "monado /usr/lib/libvulkan_lvp.so\n", "libvulkan_lvp.so"),
                         (GOOD_GPU_OUT.replace("client /usr/lib/psl-venus/libvulkan_virtio.so\n",
                                               "client /usr/lib/libvulkan_lvp.so\n"), "client"),
                         (GOOD_GPU_OUT.split("device")[0], "（没有）")]:
            s = gpu_session(out)
            with self.assertRaises(L.CaptureError) as cm:
                s.check_gpu()
            self.assertIn(why, str(cm.exception))
            self.assertFalse(s.gpu_check["ok"])                    # 失败也留下核对结果，进证据记录
        with self.assertRaises(L.CaptureError):
            gpu_session(GOOD_GPU_OUT, fc=dict(FC)).check_gpu()     # 后端没写 selftest.frames.gpu

    def test_client_env_and_check_after_the_first_frame(self):
        for gpu in ("venus", "none"):
            s = gpu_session("", gpu=gpu, fc=dict(FC, client=["psl-xr-bars", "--pattern", "eyemark"],
                                                 client_env={"VK_DRIVER_FILES": GPU_FC["icd"]}, gpu=dict(GPU_FC)))
            s.samples = []
            s.sample = mock.Mock(return_value={"seq": 5, "eyes": "LR"})
            s.check_gpu = mock.Mock()
            s.start_client()
            self.assertIn("--setenv=VK_DRIVER_FILES=/usr/share/psl-venus/psl_venus_icd.json psl-xr-bars",
                          s.sh.call_args_list[0][0][0])
            self.assertEqual(s.check_gpu.call_count, 1 if gpu == "venus" else 0)

    def test_gpu_check_goes_into_the_record(self):
        class GpuFake(FakeSession):
            def __init__(self, backend, log, art, keep=False):
                super().__init__(backend, log, art, keep)
                self.gpu_check = {"gpu": "venus", "ok": True}

        with tempfile.TemporaryDirectory() as d, \
                mock.patch("psl.emu.list_backends", lambda: ["vivian-qemu-frames-venus"]), \
                mock.patch("psl.emu.load_backend", lambda n: {"selftest": {"frames": {"gpu": {"name": "venus"}}}}), \
                mock.patch.object(L.EmuAdapter, "_session", lambda self, b: GpuFake(b, None, None)):
            FakeSession.log = []
            a = L.EmuAdapter("window", log=Path(d) / "log", art=Path(d) / "art", hypotheses=False, gpu="venus")
            a.prepare(["chain"])
            a.capture("chain", None)
            self.assertEqual(a.extra["gpu_check"], {"gpu": "venus", "ok": True})
            self.assertEqual(FakeSession.log[0], ("new", "vivian-qemu-frames-venus"))

    def test_local_venus_descriptors_differ_only_in_the_gpu_path(self):
        from psl import emu
        names = [n + "-venus" for n in ("vivian-qemu-frames", "vivian-qemu-frames-lease",
                                        "vivian-qemu-frames-dpu", "vivian-qemu-frames-dpu-lease",
                                        "vivian-qemu-frames-mr", "vivian-qemu-frames-mr-lease")]
        if not all(n in emu.list_backends() for n in names):
            self.skipTest("这份检出没有 local 的 Venus 后端描述")
        allowed = {"name", "description", "notes", "native_qemu_binary", "qemu_args", "kernel", "source"}
        for n in names:
            v, base = emu.load_backend(n), emu.load_backend(n[:-len("-venus")])
            self.assertEqual({k for k in set(v) | set(base) if v.get(k) != base.get(k)} - allowed, {"selftest"}, n)
            fv, fb = L.frames_config(v), L.frames_config(base)
            self.assertEqual(fv["gpu"]["name"], "venus")
            self.assertEqual(fv.get("notap_backend"), fb["notap_backend"] + "-venus" if fb.get("notap_backend") else None)
            self.assertEqual(fv["runtime_env"], dict(fb.get("runtime_env") or {}, VK_DRIVER_FILES=fv["gpu"]["icd"]))
            self.assertEqual(fv["client_env"]["VK_DRIVER_FILES"], fv["gpu"]["icd"])
            self.assertEqual({k for k in set(fv) | set(fb) if fv.get(k) != fb.get(k)},
                             {"gpu", "runtime_env", "client_env", "extra_packages"}
                             | ({"notap_backend"} if fb.get("notap_backend") else set())
                             | ({"session_conf"} if "lease" in n else set())
                             | ({"mr"} if "-mr" in n else set()), n)
            if "-mr" in n:                                 # MR：另外只差 GPU 路线的相机时间线（见 MrGpuDescriptorTest）
                mv, mb = fv["mr"], fb["mr"]
                self.assertEqual({k for k in set(mv) | set(mb) if mv.get(k) != mb.get(k)},
                                 {"camera_drop_ns", "camera_drop_range", "camera_span_ns", "camera_fold", "gpu_timeline"}, n)
            if "lease" in n:                               # Venus 下租约的扫描输出固定 dumb（见描述文件的 notes）
                self.assertEqual(fv["session_conf"]["set"],
                                 dict((fb.get("session_conf") or {}).get("set") or {}, LEASE_SCANOUT="dumb"))
            variant = base["kernel"].split("/")[-2]         # the Venus kernel is the same variant as the base one
            self.assertIn(variant, ("emu", "emu-hmd"), n)
            self.assertEqual(fv["gpu"]["host_checks"][-1], ["simulator/gpu/venus/kernel-export.py", variant, "--check"])
            self.assertEqual(v["kernel"], "gpu/venus/kernel-%s/Image" % variant)
            self.assertTrue(any(a.startswith("virtio-gpu-gl-pci,venus=on,") for a in v["qemu_args"]))
            self.assertFalse(any(a.startswith("virtio-gpu-pci,") for a in v["qemu_args"]))
            if fv.get("notap_backend"):
                notap = emu.load_backend(fv["notap_backend"])
                self.assertEqual(L.frames_config(notap)["gpu"]["name"], "venus")


class ModelSegmentTest(unittest.TestCase):
    """段按模型证据表的帧号定（segment_model）：故障 hook 带 at=<段内第二帧>；AP 截屏跟不上时段延长到截够 3 帧。"""

    def run_segment(self, fps, sample_s, hook="replay", start_frame=10, gpu="none"):
        clock = {"t": 0.0}
        s = object.__new__(L.Session)
        s.fc, s.samples, s.backend, s.gpu = {"frame_dir": "frames", "transcript": "t"}, [], "b", gpu
        sent = []

        def frame():
            return start_frame + int(clock["t"] * fps)

        def sample(keep_as=None):
            n = frame()
            clock["t"] += sample_s                       # 截一张屏要这么久
            smp = {"seq": n}
            s.samples.append(smp)
            return smp

        def hookf(key, suffix="", **fmt):
            sent.append((key, suffix))
            return "ok"

        s.model_frame, s.sample, s.hook = frame, sample, hookf
        s.dumps, s.pruned = [], []
        s.set_dump = s.dumps.append
        s.prune = lambda n: s.pruned.append(n) or 0
        s.fault_starts = lambda: [{"kind": "stale", "at": int(sent[-1][1].split("=")[1]),
                                   "frame": int(sent[-1][1].split("=")[1])}] if sent else []
        s.say = s.write = lambda *a: None
        fake_time = SimpleNamespace(time=lambda: clock["t"], sleep=lambda d: clock.__setitem__("t", clock["t"] + d))
        with mock.patch.object(L, "time", fake_time):
            lo, hi, kept, info = s.segment_model("x", hook)
        self.assertEqual(s.dumps, [False, True, False])          # 段首之前不落盘，段内落盘，段尾以后又关掉
        self.assertTrue(s.pruned and max(s.pruned) == lo)          # 段首之前的落盘图随即删掉，段内的不删
        return lo, hi, info, sent

    def test_software_rendering_speed_keeps_eight_frames_all_sampled(self):
        lo, hi, info, sent = self.run_segment(fps=0.125, sample_s=1.0)        # 8 秒一帧
        self.assertEqual(hi - lo + 1, L.SEGMENT_FRAMES)
        self.assertEqual(sent, [("replay", " at=%d" % (lo + 1))])
        self.assertEqual(info["ap_sampled"], list(range(lo, hi + 1)))     # 每一帧都截到了
        self.assertEqual((info["by"], info["fault_at"], info["fault_started_at"]), ("model", lo + 1, lo + 1))
        self.assertGreaterEqual(info["lead_frames"], 2)

    def test_gpu_speed_extends_the_segment_until_three_samples(self):
        lo, hi, info, sent = self.run_segment(fps=4.7, sample_s=1.7)           # Venus 在 TCG 里
        self.assertGreaterEqual(len(info["ap_sampled"]), L.AP_MIN_SAMPLES)
        self.assertGreater(hi - lo + 1, L.SEGMENT_FRAMES)
        self.assertLessEqual(hi - lo + 1, L.SEGMENT_MAX)
        self.assertTrue(18 <= info["lead_frames"] <= 30, info["lead_frames"])  # 约 5 秒的帧
        self.assertTrue(all(lo <= n <= hi for n in info["ap_sampled"]))

    def test_only_the_default_route_declares_every_frame_sampled(self):
        _, _, info, _ = self.run_segment(fps=0.125, sample_s=1.0)
        self.assertIs(info["ap_every_frame"], True)               # --gpu none：判据和原来一样严
        _, _, info, _ = self.run_segment(fps=5.0, sample_s=1.7, gpu="venus")
        self.assertIs(info["ap_every_frame"], False)              # GPU 路线：AP 侧只是采样

    def test_no_hook_no_fault_fields(self):
        lo, hi, info, sent = self.run_segment(fps=1.0, sample_s=0.5, hook=None)
        self.assertEqual(sent, [])
        self.assertIsNone(info["fault_at"])

    def test_fault_starts_are_read_from_the_transcript(self):
        with tempfile.TemporaryDirectory() as d:
            s = object.__new__(L.Session)
            s.dir, s.fc = Path(d), {"transcript": "vivian.transcript"}
            (Path(d) / "vivian.transcript").write_text(
                "X 12.0 frame fault kind=stale n=2 at=41\nX 13.0 frame fault-start kind=stale at=41 frame=41\n")
            self.assertEqual(s.fault_starts(), [{"kind": "stale", "at": 41, "frame": 41}])

    def test_incomplete_screendump_is_retried_then_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            s = object.__new__(L.Session)
            s.dir, s.fc, s.samples, s.last_seq, s.t0 = Path(d), {"mark": {}}, [], 0, 0.0
            s.write = lambda *a: None
            good = b"P6\n4 2\n255\n" + bytes(24)
            bad = b"P6\n4 2\n255\n" + bytes(10)
            outputs = [bad, good]
            s.emu = mock.Mock()
            s.emu.screendump.side_effect = lambda name, dest, timeout=60: Path(dest).write_bytes(outputs.pop(0))
            smp = s.sample()
            self.assertEqual(s.emu.screendump.call_count, 2)
            self.assertEqual(smp["size"], [4, 2])                    # 第二次截全了（标记带读不出，那是另一回事）
            outputs[:] = [bad, bad]
            n = len(s.samples)
            self.assertEqual(s.sample(), {"seq": None, "problem": "截屏不完整"})
            self.assertEqual(len(s.samples), n)                      # 两次都不全：这一次不算采样

    def test_kept_frame_falls_back_to_the_next_frame_the_model_got(self):
        with tempfile.TemporaryDirectory() as d:
            fdir = Path(d) / "frames"
            (fdir / "in").mkdir(parents=True)
            head = "#seq,kind,frame_no,file\n"
            body = "".join("%d,in,%d,in/%d.ppm\n" % (i, n, n) for i, n in enumerate((10, 12, 13)))
            (fdir / "frames.csv").write_text(head + body)
            for n in (10, 12, 13):
                (fdir / "in" / ("%d.ppm" % n)).write_bytes(b"frame %d" % n)
            s = object.__new__(L.Session)
            s.dir, s.art, s.kept = Path(d), Path(d) / "art", []
            s.fc = {"frame_dir": "frames", "link": "dpu"}
            s.write = lambda *a: None
            with mock.patch.object(L, "decode_row", lambda r, fdir, fc, source: {"seq": int(r["frame_no"])}), \
                    mock.patch.object(L, "table_window", lambda rows, lo, hi: rows):
                out = s.model_rows(10, 13, "chain", 11)              # 11 被合成器盖掉了，模型没收到
            self.assertEqual((Path(d) / "inject-base.ppm").read_bytes(), b"frame 12")
            self.assertEqual(s.kept, ["chain-f000012-in.ppm.gz"])
            self.assertEqual(s.kept_no, 12)                          # 调用方按它改 source.kept_frame（refdec 找的文件名）
            self.assertEqual([f["seq"] for f in out], [10, 12, 13])

    def test_hook_suffix_is_appended(self):
        s = object.__new__(L.Session)
        s.fc, s.backend = {"hooks": {"replay": "eyes fault stale 2"}, "model_path": "/m", "qmp_socket": "q"}, "b"
        s.emu = mock.Mock()
        s.write = lambda *a: None
        seen = []

        def exchange(argv, msgs, timeout):
            seen.append(msgs[1]["arguments"]["value"])
            return [{"return": {}}, {"return": {}}, {"return": "ok"}], True
        with mock.patch.object(L, "qmp_exchange", exchange):
            self.assertEqual(s.hook("replay", suffix=" at=7"), "ok")
        self.assertEqual(seen, ["eyes fault stale 2 at=7"])


class GpuHostTest(unittest.TestCase):
    """--gpu 的宿主一侧：补丁版 QEMU / 内核变体过时就不启动；记录里是真正的 QEMU 二进制；设备必须是 Apple GPU。"""

    def test_host_checks_block_a_stale_build(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "WORK", Path(d)):
            sd = Path(d) / "simulator/gpu/venus"
            sd.mkdir(parents=True)
            (sd / "build-vivian-qemu.py").write_text("import sys\nprint('changed: overlay: x')\nprint('rebuild needed')\nsys.exit(1)\n")
            (sd / "kernel-export.py").write_text("import sys\nprint('kernel-emu: 不是最新的')\nsys.exit(1)\n")
            out = L.host_check_problems("vivian-qemu-frames-venus", {"gpu": {"host_checks": [
                ["simulator/gpu/venus/kernel-export.py", "emu", "--check"]]}})
            self.assertEqual(len(out), 1, out)
            self.assertIn("先跑 python3 simulator/gpu/venus/kernel-build.py emu", out[0])
            (sd / "kernel-export.py").write_text("import sys\nprint('kernel-emu: 一致', sys.argv[1:])\n")
            fc = {"gpu": {"qemu_binary": "gpu/venus/prefix/bin/qemu-system-aarch64-vivian",
                          "host_checks": [["simulator/gpu/venus/build-vivian-qemu.py", "--check"],
                                          ["simulator/gpu/venus/kernel-export.py", "emu", "--check"],
                                          ["simulator/gpu/venus/missing.py"]]}}
            out = L.host_check_problems("vivian-qemu-frames-venus", fc)
            self.assertEqual(len(out), 3, out)
            self.assertIn("没有补丁版 QEMU", out[0])
            self.assertIn("rebuild needed", out[1])
            self.assertIn("python3 simulator/gpu/venus/build-vivian-qemu.py --jobs 4", out[1])
            self.assertIn("missing.py", out[2])
            q = Path(d) / "gpu/venus/prefix/bin"
            q.mkdir(parents=True)
            (q / "qemu-system-aarch64-vivian").write_text("bin")
            (sd / "build-vivian-qemu.py").write_text("print('up to date')\n")
            fc["gpu"]["host_checks"] = fc["gpu"]["host_checks"][:2]
            self.assertEqual(L.host_check_problems("vivian-qemu-frames-venus", fc), [])
            self.assertEqual(L.host_check_problems("vivian-qemu-frames", {}), [])        # --gpu none：没有宿主检查

    def real_qemu_session(self, d, wrapper_text):
        s = object.__new__(L.Session)
        s.fc = {"gpu": {"qemu_binary": "gpu/venus/prefix/bin/qemu-system-aarch64-vivian"}}
        s.be = {}
        w = Path(d) / "wrapper.sh"
        w.write_text(wrapper_text)
        s.emu = mock.Mock()
        s.emu.native_qemu_binary.return_value = w
        s.emu.model_identity.return_value = {"qemu_binary": "simulator/gpu/venus/qemu-vivian-venus.sh",
                                             "qemu_binary_sha256": "11" * 32}
        return s

    def test_record_names_the_real_qemu_binary(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(C, "WORK", Path(d).resolve()):
            q = Path(d) / "gpu/venus/prefix/bin"
            q.mkdir(parents=True)
            (q / "qemu-system-aarch64-vivian").write_bytes(b"real qemu")
            s = self.real_qemu_session(d, 'exec "$WORK/gpu/venus/prefix/bin/qemu-system-aarch64-vivian" "$@"\n')
            r = s._real_qemu()
            self.assertEqual(r["sha256"], C.sha256_file(q / "qemu-system-aarch64-vivian"))
            # 证据记录里不留宿主路径：WORK 下的二进制写成相对路径（记录里有家目录会被 evidence.validate 拒）
            self.assertEqual(r["binary"], "gpu/venus/prefix/bin/qemu-system-aarch64-vivian")
            self.assertEqual((r["wrapper"], r["wrapper_sha256"]), ("simulator/gpu/venus/qemu-vivian-venus.sh", "11" * 32))
            s2 = self.real_qemu_session(d, 'exec /usr/bin/other-qemu "$@"\n')
            with self.assertRaises(L.CaptureError):                  # 包装脚本跑的不是记下的那个二进制
                s2._real_qemu()
            s3 = self.real_qemu_session(d, "")
            s3.fc = {"gpu": {}}
            self.assertIsNone(s3._real_qemu())                       # --gpu none：model_image_id 照旧

            a = object.__new__(L.EmuAdapter)
            a.extra = {"notes": []}
            sess = mock.Mock(native=True, model_qemu=r)
            sess.emu.model_identity.return_value = {"runner": "native", "qemu_binary": "simulator/gpu/venus/qemu-vivian-venus.sh",
                                                    "qemu_binary_sha256": "11" * 32}
            a._note_runner(sess)
            mi = a.extra["model_identity"]
            self.assertEqual((mi["qemu_binary_sha256"], mi["qemu_wrapper_sha256"]), (r["sha256"], "11" * 32))

    def test_host_device_must_be_the_apple_gpu(self):
        other = GOOD_GPU_OUT.replace("Virtio-GPU Venus (Apple M4)", "Virtio-GPU Venus (llvmpipe (LLVM 21.1.0, 128 bits))")
        s = gpu_session(other)
        with self.assertRaises(L.CaptureError) as cm:
            s.check_gpu()
        self.assertIn("llvmpipe", str(cm.exception))

    def test_host_vulkan_versions_are_recorded(self):
        with tempfile.TemporaryDirectory() as d:
            cellar = Path(d) / "Cellar/molten-vk/1.4.2"
            cellar.mkdir(parents=True)
            (Path(d) / "opt").mkdir()
            (Path(d) / "opt/molten-vk").symlink_to(cellar)
            s = gpu_session(GOOD_GPU_OUT, fc=dict(FC, gpu=dict(GPU_FC, host_versions={
                "molten-vk": str(Path(d) / "opt/molten-vk"), "vulkan-loader": str(Path(d) / "opt/vulkan-loader")})))
            r = s.check_gpu()
            self.assertEqual(r["host_versions"], {"molten-vk": "1.4.2", "vulkan-loader": None})

    def test_local_venus_descriptors_check_the_host(self):
        from psl import emu
        names = [n for n in ("vivian-qemu-frames-venus", "vivian-qemu-frames-notap-venus",
                             "vivian-qemu-frames-lease-venus", "vivian-qemu-frames-lease-notap-venus",
                             "vivian-qemu-frames-mr-venus", "vivian-qemu-frames-mr-lease-venus")]
        if not all(n in emu.list_backends() for n in names):
            self.skipTest("这份检出没有 local 的 Venus 后端描述")
        for n in names:
            be = emu.load_backend(n)
            g = L.frames_config(be)["gpu"]
            variant = "emu-hmd" if "lease" in n or "-mr" in n else "emu"     # both MR descriptors boot emu-hmd
            self.assertEqual(be["kernel"], "gpu/venus/kernel-%s/Image" % variant, n)
            self.assertIn(["simulator/gpu/venus/kernel-export.py", variant, "--check"], g["host_checks"], n)
            self.assertIn(["simulator/gpu/venus/build-vivian-qemu.py", "--check"], g["host_checks"], n)
            self.assertTrue(g["device_regex"].endswith("(Apple "), n)
            self.assertIn(g["qemu_binary"], g["host_files"])
            self.assertTrue(any("MoltenVK" in f for f in g["host_files"]), n)
            self.assertTrue(g["differences_from_vendor"], n)


# ---------------------------------------------------------------- MR 的 GPU 路线（_run_mr_main_gpu）
IV72 = 13888889


class MrGpuDescriptorTest(unittest.TestCase):
    """两份 -venus 的 MR 描述：相机时间线按相机目录推出来要和 gpu_timeline 写的相同，留够余量；CPU 版不变。"""

    def test_gpu_timeline_matches_the_camera_directory(self):
        import test_mr
        from psl import emu
        names = ["vivian-qemu-frames-mr-venus", "vivian-qemu-frames-mr-lease-venus"]
        if not all(n in emu.list_backends() for n in names):
            self.skipTest("这份检出没有 local 的 Venus 后端描述")
        with tempfile.TemporaryDirectory() as d:
            src = test_mr.make_real_source(Path(d) / "src")       # 和 simulator/out/camera 同样的几何
            for n in names:
                mr = L.frames_config(emu.load_backend(n))["mr"]
                g = mr["gpu_timeline"]
                self.assertNotIn("camera_drop_ns", mr)              # 两种写法只能有一个
                self.assertTrue(mr["camera_fold"])
                drop = L.MR.exposure_slots(src, mr["camera_t0_ns"], *mr["camera_drop_range"])
                lo, hi = mr["camera_drop_range"]
                self.assertEqual(drop, [3000000 + j * 55555556 for j in range(lo, hi + 1)])
                L.MR.derive_camera_dir(src, Path(d) / n, mr["camera_t0_ns"], drop, mr["camera_span_ns"], fold=True)
                cam = L.MR.IndexedCamera(Path(d) / n)
                st, _, rc, _ = L.MR.stall_schedule(cam, mr["hz"], mr["stall"], upto=g["recover_frame"] + 64)
                self.assertEqual((st, rc), (g["stall_frame"], g["recover_frame"]), n)
                # 就绪约在第 40–100 帧、模型约 5 帧/秒时，断流前开始落盘的帧号离就绪还有至少 300 帧；断流至少 300 帧
                self.assertGreaterEqual(g["stall_frame"] - g["pre_max"] - int(5 * g["dump_margin_s"]), 300, n)
                self.assertGreaterEqual(g["recover_frame"] - g["stall_frame"], 300, n)
                self.assertEqual(set(g), {"stall_frame", "recover_frame", "pre_max", "dump_margin_s", "during_frames",
                                          "post_min", "segment_max", "svc_reset_margin_frames", "camera_guard_s",
                                          "disk_cap_gib", "min_free_gib"})
            # CPU 版和重放的变体没有 GPU 时间线，仍是第 22 帧断流、第 26 帧恢复
            for n in ["vivian-qemu-frames-mr", "vivian-qemu-frames-mr-lease"] + [v[0] for v in L.MR_REPLAY.values()]:
                mr = L.frames_config(emu.load_backend(n))["mr"]
                self.assertFalse({"camera_drop_range", "camera_fold", "gpu_timeline"} & set(mr), n)
                L.MR.derive_camera_dir(src, Path(d) / n, mr["camera_t0_ns"], mr["camera_drop_ns"], mr["camera_span_ns"])
                self.assertEqual(L.MR.stall_schedule(L.MR.Camera(Path(d) / n))[::2], (22, 26), n)


class MrWorld:
    """假的虚拟设备：合成器按帧率出帧，模型处理（落盘开着时记下落盘图），帧号到 S 判断流、上报相机异常、拦帧；
    vst recover 再开屏以后重新收帧，帧号到 R 恢复。时间是假的：time.sleep 推动它。"""

    def __init__(self, S, R, start=20, fps_on=2.0, fps_off=5.0, fps_gated=14.0, sample_s=1.0, decode_s=1.5,
                 reopen_s=2.0):
        self.S, self.R = S, R
        self.t, self.comp = 0.0, float(start)
        self.fps_on, self.fps_off, self.fps_gated = fps_on, fps_off, fps_gated
        self.sample_s, self.decode_s, self.reopen_s = sample_s, decode_s, reopen_s
        self.dump, self.display, self.state, self.life = True, "on", "pre", 0
        self.rows, self.events, self.log, self.decoded, self.errors, self.decode_log = [], [], [], [], [], []
        self.counts = {"mr_stalled": 0, "mr_abnormal": 0, "mr_recovered": 0}
        self.gated = 0
        self.marks = []                                     # 运行时日志里帧号标记的行：合成器每出一帧一行，拦帧时也记
        self.mark_tail = 4000
        self.gpu_fail_at = None
        self.restall_on_reset = False
        self.no_space = False
        self.peak = 0

    def rate(self):
        return self.fps_gated if self.display != "on" else (self.fps_on if self.dump else self.fps_off)

    def advance(self, dt):
        while dt > 1e-9:
            step = min(dt, 0.05)
            new = self.comp + self.rate() * step
            for n in range(int(self.comp) + 1, int(new) + 1):
                self.marks.append(n)
                if self.display == "on":
                    self.process(n)
                else:
                    self.gated += 1
            self.comp, self.t, dt = new, self.t + step, dt - step
            self.peak = max(self.peak, sum(1 for r in self.rows if r["present"]))

    def event(self, name, row, **args):
        self.events.append({"order": len(self.events), "name": name, "args": args, "table_seq": row["seq"]})

    def process(self, n):
        row = {"seq": len(self.rows), "frame_no": n, "dumped": self.dump, "present": self.dump, "stalled": False,
               "recovered": False, "life": self.life}
        self.rows.append(row)
        disp = str((n - 1) * IV72)
        if self.state == "pre" and n >= self.S:
            self.state, self.display, row["stalled"] = "stalled", "abnormal", True
            self.counts["mr_stalled"] += 2
            self.counts["mr_abnormal"] += 1
            for e in "LR":
                self.event("mr_stalled", row, eye=e, held=str(55), display=disp)
            self.event("mr_abnormal", row, svc="XrDisplay")
        elif self.state == "stalled":
            if n >= self.R:
                self.state, row["recovered"] = "post", True
                self.counts["mr_recovered"] += 2
                for e in "LR":
                    self.event("mr_recovered", row, eye=e, camframe="99", display=disp)
            else:
                row["stalled"] = True

    def model_frame(self):
        return self.rows[-1]["frame_no"] if self.rows else -1

    def note(self, *what):
        self.log.append(what + (self.model_frame(), round(self.t, 1)))


class FakeMrGpuSession(L.Session):
    """Session 的假版本：底层（hook、shell、截屏、证据表、落盘图、解码）换成 MrWorld；段的编排（mr_segment、
    collect_model、model_rate、wait_model_frame、disk_guard、camera_guard）用真的。"""
    world = None
    camera = None

    def __init__(self, backend, fc):
        self.backend, self.fc, self.gpu = backend, fc, "venus"
        self.samples, self.last_seq, self.started, self.kept = [], 0, False, []
        self.guest_packages, self.guest_files, self.model_image_id, self.kernel_sha256 = {}, {}, "sha256:fake", None
        self.gpu_check, self.camera_info, self.xr_path, self.n_gpu = None, {"fold": True}, None, 0
        self.lines = []

    def say(self, text):
        self.lines.append(text)

    def write(self, text):
        self.lines.append(text)

    def free_space_check(self, min_gib):
        if self.world.no_space:
            raise L.CaptureError("实例目录所在的盘只剩 1.0 GiB")
        return 100.0

    def start(self):
        self.started = True
        self.world.note("start")

    def set_dump(self, on):
        self.world.advance(0.3)
        self.world.dump = on
        self.world.note("dump", on)

    def hook(self, key, suffix="", raw=None, **fmt):
        w = self.world
        w.advance(0.3)
        w.note("hook", key)
        if key == "vst_status":
            return "ok on=1 state=%s" % ("abnormal" if w.display == "abnormal" else "on" if w.display == "on" else "off")
        if key == "vst_recover":
            w.display = "off" if w.display == "abnormal" else w.display
        if key == "mr_status":
            return "ok recs=1 stall=3 camperiod=55555556 hold=0"
        if key == "clock":
            return "ok hz=72 interval=%d t=%d frame=%d" % (IV72, (w.model_frame() - 1) * IV72, w.model_frame())
        if key == "svc_reset" and w.restall_on_reset:
            w.counts["mr_stalled"] += 2
            if w.restall_on_reset == "gate":                # 又进 abnormal：模型拦帧
                w.display = "abnormal"
        return "ok"

    def sh(self, script, timeout=300, check=True):
        w = self.world
        if "/tmp/psl-vst-ap" in script:
            w.advance(w.reopen_s)
            w.display = "on" if w.display == "off" else w.display
            w.note("display_on")
            return 0, "ok state=on"
        w.advance(2.0)
        if "systemctl --user stop monado" in script:
            w.life, w.comp = w.life + 1, 0.0               # 合成器重启：帧号从 1 重新开始
            w.note("restart")
        return 0, ""

    def start_client(self):
        self.world.advance(1.0)
        self.world.note("start_client")
        self.last_seq = int(self.world.comp)
        self.check_gpu()

    def check_gpu(self):
        self.n_gpu += 1
        self.world.note("check_gpu")
        if self.world.gpu_fail_at == self.n_gpu:
            self.gpu_check = {"ok": False, "n": self.n_gpu}
            raise L.CaptureError("--gpu venus：客体里实际用的不是选中的 GPU：llvmpipe")
        self.gpu_check = {"ok": True, "n": self.n_gpu}
        return self.gpu_check

    def sample(self, keep_as=None):
        w = self.world
        w.advance(w.sample_s)
        n = int(w.comp)
        smp = {"seq": n, "size": self.fc["size"], "t_ns": int(w.t * 1e9), "digest": "%064x" % n, "eyes": "LR"}
        self.samples.append(smp)
        self.last_seq = n
        return smp

    def model_frame(self):
        return self.world.model_frame()

    def max_seq(self):
        return len(self.world.rows) - 1

    def input_rows(self, after_seq=-1):
        return [{"seq": r["seq"], "frame_no": r["frame_no"], "file": "in/%06d.ppm" % r["seq"] if r["dumped"] else "-"}
                for r in self.world.rows if r["seq"] > after_seq]

    def dumped_seqs(self, lo, hi, after_seq=-1):
        return [r["seq"] for r in self.world.rows if r["present"] and lo <= r["frame_no"] <= hi and r["seq"] > after_seq]

    def prune_rolling(self, keep_from, after_seq=-1, protect=(), keep_to=None):
        n = 0
        for r in self.world.rows:
            out = r["frame_no"] < keep_from or (keep_to is not None and r["frame_no"] > keep_to)
            if r["present"] and r["seq"] > after_seq and out and r["seq"] not in protect:
                r["present"] = False
                n += 1
        return n

    def file_present(self, name):
        return name != "-" and self.world.rows[int(name[3:9])]["present"]

    def frame_dir_bytes(self):
        return sum(123 * 10 ** 6 for r in self.world.rows if r["present"])

    def mr_settle_seqs(self, seqs, timeout=0):
        return True

    def mr_state(self):
        tl = {}
        for r in self.world.rows:
            t = (r["frame_no"] - 1) * IV72
            tl[r["seq"]] = {"seq": r["seq"], "frame_no": r["frame_no"], "t": t, "hz": 72,
                            "eyes": {e: {"stalled": r["stalled"], "recovered": r["recovered"]} for e in "LR"}}
        return [], {"timeline": tl, "events": [dict(e) for e in self.world.events], "reports": {}, "camera": self.camera,
                    "screen": None}

    def mr_state_cached(self):
        return self.mr_state()

    def mr_decode(self, seqs, cache, keep=None, raw_dir=None, state=None):
        w = self.world
        for q in seqs:
            if q in cache:
                continue
            r = w.rows[q]
            if not r["present"]:
                w.errors.append(("没有落盘图", q))
            w.advance(w.decode_s)
            t = (r["frame_no"] - 1) * IV72
            exp = {e: {"camera": k, "cam_frame": 1, "expose": 0, "image": "x", "new": not r["stalled"], "no_new": 0,
                       "stalled": r["stalled"], "recovered": r["recovered"], "head_time": t} for k, e in enumerate("LR")}
            base = {"seq": r["frame_no"], "table_seq": q, "t_ns": 0, "file": "in/x"}
            inp = dict(base, kind="in", size=self.fc["size"], mr={"t": t, "hz": 72, "expect": exp}, mr_model={})
            if keep and keep[1] == q:
                inp["kept"] = "%s-f%06d-in.ppm.gz" % (keep[0], r["frame_no"])
                self.kept.append(inp["kept"])
            cache[q] = [inp] + [dict(base, kind="eye" + e, size=self.fc["panel_size"],
                                     mr={"t": t, "hz": 72, "expect": exp[e], "regions": {
                                         x: {"samples": 10, "bad": 0, "max_abs": 0, "neighbour": 0, "first_bad": None}
                                         for x in L.MR.REGIONS}}) for e in "LR"]
            r["present"] = False
            w.decoded.append(q)
            w.decode_log.append((q, w.model_frame()))

    def mr_prune(self, upto_seq, cache):
        for r in self.world.rows:
            if r["seq"] <= upto_seq and r["seq"] not in cache:
                r["present"] = False

    def scan(self):
        return dict(self.world.counts)

    def runtime_aux_snapshot(self):
        self.world.advance(0.5)
        return {n: n for n in self.world.marks[-self.world.mark_tail:]}     # 同 tail -n：后面的盖掉前面的

    def outputs(self):
        return {}

    def finish(self):
        self.world.note("finish")
        self.xr_path = self.fc["path"]
        return [], {}, {"cell": "8"}, {}

    def close(self):
        self.world.note("close")


class MrGpuFlowTest(unittest.TestCase):
    """_run_mr_main_gpu 的编排：用假的设备跑完整个正向运行，查 hook 的先后、落盘的开关、各段的来历和失败时的报错。"""

    @classmethod
    def setUpClass(cls):
        import test_mr
        cls.tmp = tempfile.TemporaryDirectory()
        src = test_mr.make_real_source(Path(cls.tmp.name) / "src")
        drop = L.MR.exposure_slots(src, test_mr.T0_REAL, 30, 70)     # 缩短的时间线：断流和恢复都早，假的设备跑得快
        L.MR.derive_camera_dir(src, Path(cls.tmp.name) / "cam", test_mr.T0_REAL, drop, 30 * 10 ** 9, fold=True)
        cls.cam = L.MR.IndexedCamera(Path(cls.tmp.name) / "cam")
        st, _, rc, _ = L.MR.stall_schedule(cls.cam)
        cls.S, cls.R = st, rc

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def fc(self, **gt):
        g = {"stall_frame": self.S, "recover_frame": self.R, "pre_max": 12, "dump_margin_s": 3, "during_frames": 4,
             "post_min": 8, "segment_max": 32, "svc_reset_margin_frames": 8, "camera_guard_s": 2, "disk_cap_gib": 6,
             "min_free_gib": 25}
        g.update(gt)
        return dict(FC, link="mr", path="lease", size=[4 * EW, EH], panel_size=[EW, EH], frame_timeout=30,
                    display_tool="stageb-qemu/out/b12/bin/psl-vst-ap", display_on=["on", "72", "--bypass"],
                    client=["psl-xr-bars", "--pattern", "mr"],
                    mr={"format": "实验格式", "pattern": "mr", "min_frames": 4, "stall": 3, "hz": 72,
                        "camera_drop_range": [30, 70], "camera_span_ns": 30 * 10 ** 9, "camera_fold": True, "gpu_timeline": g})

    def run_flow(self, world, cases=None, **gt):
        fc = self.fc(**gt)
        s = FakeMrGpuSession("vivian-qemu-frames-mr-lease-venus", fc)
        s.world, s.camera = world, self.cam
        clock = SimpleNamespace(time=lambda: world.t, monotonic=lambda: world.t, sleep=world.advance,
                                strftime=lambda *a: "x")
        with tempfile.TemporaryDirectory() as d, \
                mock.patch("psl.emu.list_backends", lambda: ["vivian-qemu-frames-mr-lease-venus"]), \
                mock.patch("psl.emu.load_backend", lambda n: {"selftest": {"frames": {"gpu": {"name": "venus"}}}}), \
                mock.patch.object(L.EmuAdapter, "_session", lambda self, b: s), \
                mock.patch.object(L, "time", clock):
            a = L.EmuAdapter("lease", log=Path(d) / "log", art=Path(d) / "art", link="mr", gpu="venus")
            a.prepare(cases or list(L.MR_LIVE))
            a._run_mr_main_gpu()
        return a, s

    def at(self, world, *what):
        return [e for e in world.log if e[:len(what)] == what]

    def test_full_run(self):
        w = MrWorld(self.S, self.R, start=5)
        # 运行时日志只留最后这么多行（真机是 4000 行，按断流的长度缩小）：断流前后两段的日志要在解码之前取
        w.mark_tail = (self.R - self.S) + 2 * 32
        guards = []
        real_guard = L.Session.camera_guard

        def guard(s, guard_s):
            guards.append(s.model_frame())
            return real_guard(s, guard_s)

        with mock.patch.object(FakeMrGpuSession, "camera_guard", guard):
            a, s = self.run_flow(w)
        self.assertNotIn("main", a.errors, a.errors.get("main"))
        self.assertEqual(set(a.captures), set(L.MR_LIVE))
        self.assertEqual(w.errors, [])                                    # 解的每一帧都有落盘图
        log, names = [e[:2] for e in w.log], [e[0] for e in w.log]
        # 客户端起来之前关掉落盘；断流之前的基准取在帧号 S 之前
        self.assertLess(log.index(("dump", False)), names.index("start_client"))
        self.assertLess(a.extra["mr_marks"]["ready"]["model_frame"], self.S)
        pre_dump_at = a.extra["mr_marks"]["ready"]["pre_dump_at"]
        ons = self.at(w, "dump", True)
        stall_on = next(e for e in ons if e[2] >= pre_dump_at)
        self.assertLess(stall_on[2], self.S - 12)                         # 断流前的一段开始落盘时离 S 还有 pre_max 帧以上
        # 先清异常再开屏；开屏以后落了 during_frames 帧才关
        i_rec, i_on = log.index(("hook", "vst_recover")), names.index("display_on")
        self.assertLess(i_rec, i_on)
        off_after = next(i for i, e in enumerate(w.log) if i > i_on and e[:2] == ("dump", False))
        seq_on = a.extra["mr_marks"]["stall"]["seq_at_recover"]
        dumped_during = [r for r in w.rows if r["seq"] > seq_on and r["dumped"] and r["stalled"]]
        self.assertGreaterEqual(len(dumped_during), 4)
        # 恢复之前重新打开落盘
        rec_on = next(e for i, e in enumerate(w.log) if i > off_after and e[:2] == ("dump", True))
        self.assertLess(rec_on[2], self.R)
        # 复位不早于安全帧号；结束前再核对一次 GPU
        mk = a.extra["mr_marks"]
        reset = self.at(w, "hook", "svc_reset")[0]
        self.assertGreaterEqual(reset[2], mk["svc-reset"]["safe_from"])
        self.assertGreaterEqual(reset[2], L.MR.svc_reset_safe_from(self.cam, [], 90, 3, 8))     # 独立再推一遍
        self.assertEqual(names[names.index("finish") - 4], "check_gpu")
        self.assertEqual(s.n_gpu, 4)                                      # 就绪、合成器重启、多图层、结束时
        self.assertEqual(a.extra["gpu_check"]["n"], 3)                   # 最后一次起客户端时的核对（同默认路径）
        self.assertEqual(a.extra["gpu_check_end"]["n"], 4)
        # 断流期间：至少 2 帧断流中的输入；恢复那一帧在断流期间里，不在恢复后的一段里
        cap = a.captures["camera-stall"]
        dist = cap["mr"]["disturbance"]
        during_in = [f for f in dist["during"] if f["kind"] == "in"]
        self.assertGreaterEqual(len([f for f in during_in if f["mr"]["expect"]["L"]["stalled"]]), 2)
        rec_frames = [f["seq"] for f in during_in if f["mr"]["expect"]["L"]["recovered"]]
        self.assertEqual(len(rec_frames), 1)
        self.assertNotIn(rec_frames[0], [f["seq"] for f in cap["mr"]["post"]["model"]])
        self.assertEqual(dist["predicted_display_ns"], (dist["schedule"]["expected_stall_frame_no"] - 1) * IV72)
        self.assertEqual(dist["schedule"]["expected_recover_frame_no"], rec_frames[0])
        self.assertGreaterEqual(dist["schedule"]["expected_stall_frame_no"], self.S)
        self.assertIn("GPU 路线", cap["source"]["hook"])
        # 每一段都带着来历，AP 侧只是采样
        for case in L.MR_LIVE:
            c = a.captures[case]
            for part in [c] + ([c["mr"]["post"]] if c["mr"].get("post") else []):
                self.assertIs(part["source"]["segment"]["ap_every_frame"], False, case)
                self.assertTrue(part["model"], case)
        # 采样模式的三个检查点：截屏采到的帧在段里、模型收到的帧都是 AP 提交过的（截屏或运行时日志里有）、段内完整
        for case in L.MR_LIVE:
            c = a.captures[case]
            for part in [c] + ([c["mr"]["post"]] if c["mr"].get("post") else []):
                st = {x["id"]: x for x in D.judge(part)}
                for sid in ("ap-frames", "model-frames", "model-continuity"):
                    self.assertEqual(st[sid]["status"], "PASS", (case, part["source"]["window"], sid, st[sid]["actual"]))
        # 相机目录的余量：chain 之后、断流之后，以及之后每一段之前都看一次
        self.assertEqual(len(guards), 6)
        self.assertEqual(a.extra["mr_gpu_timeline"]["chain_from"], "chain")
        self.assertTrue(any(k.startswith("chain-") and k.endswith("-in.ppm.gz") for k in a.extra["kept"]))
        self.assertLessEqual(s.disk_peak, 6 * 2 ** 30)                   # 落盘图的峰值在上限之内
        self.assertEqual(names[-1], "close")
        self.assertEqual(self.at(w, "dump")[-1][1], False)
        # 判定：断流的检查点按排定的时间线核对
        st = {x["id"]: x for x in D.judge(cap)}
        self.assertEqual(st["mr-disturbance"]["status"], "FAIL")          # 假设备没有模型自报的相机帧，这里只看时间线那一条
        self.assertNotIn("排定的时间线", st["mr-disturbance"]["actual"])
        self.assertNotIn("排定的时间线", st["mr-recovery"]["actual"])
        dist["schedule"] = dict(dist["schedule"], expected_stall_frame_no=dist["schedule"]["expected_stall_frame_no"] + 1,
                                expected_recover_frame_no=dist["schedule"]["expected_recover_frame_no"] + 1)
        st = {x["id"]: x for x in D.judge(cap)}
        self.assertIn("排定的时间线", st["mr-disturbance"]["actual"])
        self.assertIn("排定的时间线", st["mr-recovery"]["actual"])

    def test_backlog_is_decoded_during_the_stall_until_the_deadline(self):
        w = MrWorld(self.S, self.R, start=5, fps_off=2.0)
        with mock.patch.object(L, "MR_DECODE_GUESS_S", 2.0):
            a, s = self.run_flow(w, cases=["chain", "camera-stall"])
        self.assertNotIn("main", a.errors, a.errors.get("main"))
        mk = a.extra["mr_marks"]
        reopen = mk["stall"]["seq_at_recover"]
        rec_on = next(e for e in w.log if e[:2] == ("dump", True) and e[2] > self.S)
        early = [(q, n) for q, n in w.decode_log if n < rec_on[2] and w.rows[q]["frame_no"] < self.R]
        self.assertTrue(early)                                            # 断流期间解了一部分
        self.assertTrue(all(n < self.R for _, n in early))                # 都在恢复帧之前
        chain_seqs = {f["table_seq"] for f in a.captures["chain"]["model"]}
        order = [q for q, _ in w.decode_log]
        stall_seqs = {f["table_seq"] for f in a.captures["camera-stall"]["model"]} | \
            {f["table_seq"] for f in a.captures["camera-stall"]["mr"]["disturbance"]["during"] if f["kind"] == "in"}
        self.assertLess(max(order.index(q) for q in stall_seqs if q <= reopen + 4),
                        min(order.index(q) for q in chain_seqs))           # chain 段排在断流的帧后面解
        self.assertEqual(w.errors, [])
        self.assertTrue(all(not r["present"] for r in w.rows))            # 最后一帧落盘图都不剩

    def test_chain_falls_back_to_stall_post(self):
        w = MrWorld(self.S, self.R, start=40)                            # 断流之前放不下 chain 段
        a, s = self.run_flow(w, cases=["chain", "camera-stall"])
        self.assertNotIn("main", a.errors, a.errors.get("main"))
        self.assertEqual(a.extra["mr_gpu_timeline"]["chain_from"], "stall-post")
        self.assertEqual(a.captures["chain"]["source"]["window"], a.captures["camera-stall"]["mr"]["post"]["source"]["window"])
        self.assertTrue(any(k.startswith("stall-post-") and k.endswith("-in.ppm.gz") for k in a.extra["kept"]))
        self.assertNotIn("hz-post", [e[1] for e in w.log if e[0] == "hook"])
        self.assertEqual(self.at(w, "hook", "svc_reset"), [])

    def test_ready_too_late_names_the_knob(self):
        w = MrWorld(self.S, self.R, start=self.S - 30)
        a, s = self.run_flow(w)
        self.assertIn("调大 gpu_timeline.stall_frame", a.errors["main"])
        self.assertEqual(a.captures, {})
        self.assertEqual(self.at(w, "dump")[-1][1], False)                # 收尾照样关落盘

    def test_reopen_after_the_stall_is_almost_over(self):
        w = MrWorld(self.S, self.R, start=5, reopen_s=(self.R - self.S) / 14.0)
        a, s = self.run_flow(w)
        self.assertIn("加长断流", a.errors["main"])
        self.assertNotIn("camera-stall", a.captures)
        self.assertEqual(self.at(w, "dump")[-1][1], False)
        self.assertTrue(a.captures["chain"]["model"])                     # 断流之前采的 chain 段出错以后照样解、照样判

    def test_restall_after_svc_reset_fails(self):
        for how in (True, "gate"):
            w = MrWorld(self.S, self.R, start=5)
            w.restall_on_reset = how
            a, s = self.run_flow(w)
            self.assertIn("svc_reset_margin_frames", a.errors["main"], how)
            self.assertIn("hz-switch", a.captures)                       # 之前采完的段照样判
            self.assertNotIn("svc-reset", a.captures, how)               # 复位这个用例报上面的错，不拿那一段判
            a._ran.add("main")                                           # 正向运行上面已经跑过
            with self.assertRaises(L.CaptureError) as cm:
                a.capture("svc-reset", None)
            self.assertIn("svc_reset_margin_frames", str(cm.exception))

    def test_gpu_check_failing_at_the_end_gives_no_captures(self):
        w = MrWorld(self.S, self.R)
        w.gpu_fail_at = 4
        a, s = self.run_flow(w)
        self.assertIn("结束时的 GPU 核对没有通过", a.errors["main"])
        self.assertEqual(a.captures, {})
        self.assertEqual(a.extra["gpu_check_end"], {"ok": False, "n": 4})

    def test_no_space_and_schedule_mismatch(self):
        w = MrWorld(self.S, self.R)
        w.no_space = True
        a, s = self.run_flow(w)
        self.assertIn("GiB", a.errors["main"])
        self.assertNotIn("start", [e[0] for e in w.log])                   # 没起虚拟设备
        a, s = self.run_flow(MrWorld(self.S, self.R), stall_frame=self.S + 1)
        self.assertIn("让两边相同", a.errors["main"])

    def test_disk_cap_stops_the_run(self):
        w = MrWorld(self.S, self.R)
        a, s = self.run_flow(w, disk_cap_gib=1)                          # 断流前滚动保留的 12 帧就超过 1 GiB
        self.assertIn("disk_cap_gib", a.errors["main"])
        self.assertIn("帧没解", a.errors["main"])                         # 报错里有占用明细
        self.assertEqual(self.at(w, "dump")[-1][1], False)

    def test_post_segment_fits_under_the_disk_cap(self):
        # 积压的帧还在盘上：恢复后的一段缩短到放得下的帧数，峰值不过上限
        w = MrWorld(self.S, self.R, start=5)
        a, s = self.run_flow(w, cases=["chain", "camera-stall"], disk_cap_gib=4)
        self.assertNotIn("main", a.errors, a.errors.get("main"))
        post_max = a.extra["mr_marks"]["stall"]["post_max_frames"]
        self.assertLess(post_max, 32)
        lo, hi = a.captures["camera-stall"]["mr"]["post"]["source"]["window"]
        self.assertLessEqual(hi - lo + 1, post_max)
        self.assertLessEqual(s.disk_peak, 4 * 2 ** 30)
        self.assertTrue(any("落盘图上限" in x for x in s.lines))
        # 连 post_min 帧都放不下：恢复之后马上报错，写明要改哪一项
        w = MrWorld(self.S, self.R, start=5)
        a, s = self.run_flow(w, cases=["chain", "camera-stall"], disk_cap_gib=3)
        self.assertIn("恢复后的一段只放得下", a.errors["main"])
        self.assertIn("disk_cap_gib", a.errors["main"])
        self.assertNotIn("camera-stall", a.captures)
        self.assertEqual(self.at(w, "dump")[-1][1], False)


class MrGpuSegmentTest(unittest.TestCase):
    """mr_segment：段按模型帧号定，截屏跟不上时延长到 3 个采样，最长 max_frames；给了段首而打开落盘时已经过了它就报错。"""

    def seg(self, world, **kw):
        s = FakeMrGpuSession("b", dict(MrGpuFlowTest.fc(SimpleNamespace(S=10 ** 6, R=2 * 10 ** 6))))
        s.world = world
        clock = SimpleNamespace(time=lambda: world.t, monotonic=lambda: world.t, sleep=world.advance)
        with mock.patch.object(L, "time", clock):
            s.set_dump(False)
            return s.mr_segment("x", {}, **kw), s

    def test_sampled_enough_keeps_the_minimum(self):
        win, s = self.seg(MrWorld(10 ** 6, 2 * 10 ** 6, fps_on=1.0, fps_off=1.0))
        self.assertEqual(win["hi"] - win["lo"] + 1, 8)
        self.assertGreaterEqual(len(win["segment"]["ap_sampled"]), 3)
        self.assertEqual(win["seqs"], [r["seq"] for r in s.world.rows if win["lo"] <= r["frame_no"] <= win["hi"]])
        self.assertIs(win["segment"]["ap_every_frame"], False)
        self.assertEqual([e[1] for e in s.world.log if e[0] == "dump"], [False, True, False])

    def test_extends_until_three_samples_and_caps(self):
        win, _ = self.seg(MrWorld(10 ** 6, 2 * 10 ** 6, fps_on=5.0, fps_off=5.0, sample_s=1.5))
        self.assertGreater(win["hi"] - win["lo"] + 1, 8)
        self.assertGreaterEqual(len(win["segment"]["ap_sampled"]), 3)
        self.assertLessEqual(win["hi"] - win["lo"] + 1, 32)
        win, _ = self.seg(MrWorld(10 ** 6, 2 * 10 ** 6, fps_on=30.0, fps_off=30.0, sample_s=1.6), max_frames=32)
        self.assertEqual(win["hi"] - win["lo"] + 1, 32)                   # 截不够 3 个也不超过 32 帧
        self.assertLess(len(win["segment"]["ap_sampled"]), 3)

    def test_samples_from_before_a_compositor_restart_do_not_count(self):
        # 合成器重启以后帧号从 1 重新数：上一次的截屏落在同一段帧号里也不算这一段采到的
        w = MrWorld(10 ** 6, 2 * 10 ** 6, fps_on=5.0, fps_off=5.0, sample_s=1.5)
        s = FakeMrGpuSession("b", dict(MrGpuFlowTest.fc(SimpleNamespace(S=10 ** 6, R=2 * 10 ** 6))))
        s.world = w
        s.samples = [{"seq": n, "size": s.fc["size"], "t_ns": 0, "digest": "0" * 64, "eyes": "LR"} for n in range(1, 400)]
        clock = SimpleNamespace(time=lambda: w.t, monotonic=lambda: w.t, sleep=w.advance)
        with mock.patch.object(L, "time", clock):
            s.set_dump(False)
            win = s.mr_segment("x", {})
        own = {x["seq"] for x in s.samples[win["i0"]:win["i1"]] if win["lo"] <= x["seq"] <= win["hi"]}
        self.assertGreaterEqual(len(own), 3)
        self.assertGreater(win["hi"] - win["lo"] + 1, 8)                  # 只算自己的截屏，段延长了
        self.assertEqual(sorted(own), win["segment"]["ap_sampled"])

    def test_explicit_start_already_passed(self):
        w = MrWorld(10 ** 6, 2 * 10 ** 6, start=100)
        w.advance(1.0)
        with self.assertRaises(L.CaptureError) as cm:
            self.seg(w, lo=50)
        self.assertIn("dump_margin_s", str(cm.exception))
        self.assertEqual([e[1] for e in w.log if e[0] == "dump"][-1], False)
        win, _ = self.seg(MrWorld(10 ** 6, 2 * 10 ** 6, start=100), lo=200, margin_s=3.0)
        self.assertEqual(win["lo"], 200)
        self.assertGreater(win["segment"]["lead_frames"], 0)


class MrGpuHelperTest(unittest.TestCase):
    """GPU 路线 Session 的小工具：增量读 transcript、落盘图的选取和滚动删除、磁盘和相机目录的保护、调度、重放的来历。"""

    def session(self, d, fc=None):
        s = object.__new__(L.Session)
        s.dir, s.fc, s.gpu, s.backend = Path(d), fc or dict(MrTranscriptTest.FC2, frame_dir="frames"), "venus", "b"
        s.say = s.write = lambda *a: None
        return s

    def test_transcript_scanner_reads_only_what_is_new(self):
        with tempfile.TemporaryDirectory() as d:
            s = self.session(d)
            path = Path(d) / s.fc["transcript"]
            path.write_text("5 X frame cam why=stalled eye=L cam=0 held=1 frames=3 display=27777778\n"
                            "6 S x svc report msg=CAMERA_ABNORMAL\n7 X frame cam why=stalled eye=R")
            self.assertEqual(s.scan(), {"mr_stalled": 1, "mr_abnormal": 1, "mr_recovered": 0})     # 最后一行还没写完
            with open(str(path), "a") as fh:
                fh.write(" cam=1 held=2 frames=3 display=27777778\n")
            self.assertEqual(s.scan()["mr_stalled"], 2)
            with open(str(path), "a") as fh:
                fh.write("9 S frame cam recovered eye=L cam=0 camframe=9 stalled_frames=3 display=1\n")
            self.assertEqual(s.scan(), {"mr_stalled": 2, "mr_abnormal": 1, "mr_recovered": 1})
            self.assertEqual(s._scanner.offset, path.stat().st_size)

    def test_dumped_seqs_and_rolling_prune(self):
        with tempfile.TemporaryDirectory() as d:
            fdir = Path(d) / "frames"
            for k in ("in", "eyeL", "eyeR"):
                (fdir / k).mkdir(parents=True)
            head = "#seq,kind,frame_no,frame_no_src,status,file\n"
            lines = []
            for q, n, dumped in ((0, 5, True), (1, 6, False), (2, 7, True), (3, 8, True), (4, 2, True)):   # 4：重启后
                files = {}
                for k in ("in", "eyeL", "eyeR"):
                    files[k] = "%s/%06d-f%06d.ppm" % (k, q, n) if dumped else "-"
                    if dumped:
                        (fdir / files[k]).write_bytes(b"x" * 10)
                lines.append("%d,in,%d,pixel,ok,%s\n" % (q, n, files["in"]))
                lines += ["%d,%s,%d,pixel,ok,%s\n" % (q, k, n, files[k]) for k in ("eyeL", "eyeR")]
            (fdir / "frames.csv").write_text(head + "".join(lines))
            s = self.session(d)
            self.assertEqual(s.dumped_seqs(5, 8), [0, 2, 3])
            self.assertEqual(s.dumped_seqs(1, 8, after_seq=3), [4])
            self.assertEqual(s.max_seq(), 4)
            self.assertEqual(s.frame_dir_bytes(), 4 * 3 * 10)
            self.assertEqual(s.prune_rolling(8, after_seq=-1, protect=[2]), 2 * 3)     # 帧 5、重启后的 2；7 受保护，8 不小于 8
            self.assertEqual(s.dumped_seqs(1, 8), [2, 3])
            self.assertFalse((fdir / "eyeL/000000-f000005.ppm").exists())
            self.assertEqual(s.prune_rolling(8, protect=[2]), 0)                     # 删过的不再删
            with mock.patch.object(L.Session, "set_dump") as off:
                self.assertEqual(s.disk_guard(1), 2 * 3 * 10)
                self.assertEqual(s.disk_peak, 60)
                with self.assertRaises(L.CaptureError) as cm:
                    s.disk_guard(10 / 2 ** 30)
                self.assertIn("disk_cap_gib", str(cm.exception))
                off.assert_called_once_with(False)

    def test_free_space_and_camera_guard(self):
        import test_mr
        with tempfile.TemporaryDirectory() as d:
            s = self.session(d)
            with mock.patch.object(L.shutil, "disk_usage", lambda p: SimpleNamespace(free=20 * 2 ** 30)):
                self.assertAlmostEqual(s.free_space_check(15), 20.0)
                with self.assertRaises(L.CaptureError) as cm:
                    s.free_space_check(25)
                self.assertIn("min_free_gib", str(cm.exception))
            s.camera = L.MR.Camera(test_mr.make_camera(Path(d) / "cam", exposures=8))   # 最后一次曝光在 28 个间隔
            end = 28 * IV72 + 2 * 4 * IV72
            s.hook = lambda key: "ok hz=72 interval=13888889 t=%d frame=3" % (end - 2 * 10 ** 9)
            self.assertEqual(s.camera_guard(1.0), end - 2 * 10 ** 9)
            with self.assertRaises(L.CaptureError) as cm:
                s.camera_guard(3.0)
            self.assertIn("camera_span_ns", str(cm.exception))
            s.hook = lambda key: "ok"
            with self.assertRaises(L.CaptureError):
                s.camera_guard(1.0)

    def test_runtime_snapshot_takes_the_latest_line_for_a_frame(self):
        with tempfile.TemporaryDirectory() as d:
            s = self.session(d, dict(FC))
            b = lambda n: F.encode(n).hex()                                     # noqa: E731
            s.sh = mock.Mock(return_value=(0, "mark: frame 3 bytes %s target 4x4\nmark: frame 3 bytes %s target 4x4\n"
                                           % (b(9), b(3))))
            self.assertEqual(s.runtime_aux_snapshot(), {3: 3})
            self.assertIn("tail -n 4000", s.sh.call_args[0][0])

    def test_wait_model_frame_times_out_when_the_model_stops(self):
        s = object.__new__(L.Session)
        s.fc = {"frame_timeout": 5}
        clock = {"t": 0.0}
        s.model_frame = lambda: min(10, 3 + int(clock["t"]))
        polled = []
        fake = SimpleNamespace(time=lambda: clock["t"], sleep=lambda dt: clock.__setitem__("t", clock["t"] + dt))
        with mock.patch.object(L, "time", fake):
            self.assertEqual(s.wait_model_frame(8, on_poll=polled.append), 8)
            self.assertTrue(polled and polled[0] == 3)
            with self.assertRaises(L.CaptureError) as cm:
                s.wait_model_frame(20, what="测试")
        self.assertIn("停在 10", str(cm.exception))

    def test_replay_borrows_the_segment_only_from_a_gpu_chain(self):
        self.assertIsNone(L.replay_segment({"window": [5, 8]}))                     # 默认路径的 chain 段没有来历
        seg = {"by": "model", "lo": 40, "hi": 52, "ap_sampled": [41, 47, 52], "ap_every_frame": False}
        got = L.replay_segment({"window": [40, 52], "segment": seg})
        self.assertEqual(got, dict(seg, replay_of="chain", ap_window=[40, 52]))
        self.assertNotIn("ap_window", seg)

    def test_dispatch_by_gpu(self):
        for gpu, want in (("none", "_run_mr_main"), ("venus", "_run_mr_main_gpu")):
            with mock.patch("psl.emu.list_backends", lambda: ["vivian-qemu-frames-mr-venus"]), \
                    mock.patch("psl.emu.load_backend", lambda n: {"selftest": {"frames": {"gpu": {"name": "venus"}}}}), \
                    mock.patch.object(L.EmuAdapter, "_run_mr_main") as cpu, \
                    mock.patch.object(L.EmuAdapter, "_run_mr_main_gpu") as gpu_run, \
                    mock.patch.object(L.EmuAdapter, "_run_mr_replay"):
                a = L.EmuAdapter("window", link="mr", gpu=gpu)
                a.prepare(["chain"])
                with self.assertRaises(L.CaptureError):
                    a.capture("chain", None)                 # 假的运行没有留下采集结果
                self.assertEqual((cpu.call_count, gpu_run.call_count), (1, 0) if want == "_run_mr_main" else (0, 1))

    def test_default_windows_give_captures_without_a_segment(self):
        a = L.EmuAdapter("window", link="mr")
        s = SimpleNamespace(fc=dict(MrTranscriptTest.FC2), samples=[{"seq": 5, "size": [4 * EW, EH], "t_ns": 1, "digest": "d"}],
                            backend="b")
        cache = {0: [{"kind": "in", "seq": 5, "table_seq": 0}]}
        cap = a._mr_cap(s, {"lo": 5, "hi": 5, "seqs": [0], "i0": 0, "i1": 1}, cache, [], {}, {})
        self.assertNotIn("segment", cap["source"])
        self.assertEqual(cap["ap"][0]["seq"], 5)
        seg = {"by": "model", "ap_every_frame": False}
        cap = a._mr_cap(s, {"lo": 5, "hi": 5, "seqs": [0], "i0": 0, "i1": 1, "segment": seg, "aux": {5: 5}}, cache, [], {}, {})
        self.assertEqual((cap["source"]["segment"], cap["ap"][0]["aux_seq"]), (seg, 5))
