"""framemark：帧号标记带、眼标记图案的独立解码，区域比对。纯像素运算，不需要 docker 或虚拟机。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from psl import framemark as F  # noqa: E402

EW, EH = 240, 480              # 小尺寸的眼图：S = 10


def frame(eyes="LR", frame_no=None, kind="in"):
    """左右拼起来的一帧（bytearray），可选在左上角画标记带。"""
    px = F.side_by_side([F.eyemark_image(EW, EH, e) for e in eyes], EW, EH)
    w = EW * len(eyes)
    if frame_no is not None:
        F.draw_band(px, w, EH, frame_no, kind, cell=2)
    return w, EH, px


class BandTest(unittest.TestCase):
    def test_reference_vectors(self):
        # 运行时和设备模型各自打出来的字节、阶段 B 参考实现的输出（独立的实现；接口文档 §3.2 表里帧号 0 那一行
        # 写的 …f1 与这三份都不符，按 §3.2 的 CRC 定义算出来是 …5b）
        self.assertEqual(F.encode(0).hex(), "5a1000000000005b")
        self.assertEqual(F.encode(123).hex(), "5a100000007b006e")
        self.assertEqual(F.encode(1).hex(), "5a1000000001004e")
        self.assertEqual(F.encode(12).hex(), "5a100000000c00a7")
        self.assertEqual(F.encode(12, "eyeL").hex(), "5a110000000c008e")
        self.assertEqual(F.encode(12, "eyeR").hex(), "5a120000000c00f5")
        self.assertEqual(F.parse_bytes(bytes.fromhex("5a12deadbeef00") + bytes([F.crc8(bytes.fromhex("5a12deadbeef00"))])),
                         {"frame_no": 0xDEADBEEF, "kind": "eyeR", "flags": 0})

    def test_round_trip(self):
        for cell, origin, w, h in ((8, "tl", 512, 16), (4, "tl", 300, 9), (8, "bl", 600, 40), (2, "tl", 128, 2)):
            px = bytearray(b"\x40\x80\xc0" * (w * h))
            F.draw_band(px, w, h, 123456, "eyeL", cell, origin)
            got = F.decode_band(bytes(px), w, h, cell, origin)
            self.assertEqual((got["frame_no"], got["kind"], got["flags"]), (123456, "eyeL", 0), (cell, origin))
            self.assertEqual(got["bytes"], F.encode(123456, "eyeL").hex())

    def test_rejections(self):
        w, h = 512, 8
        px = bytearray(b"\x00" * (w * h * 3))
        F.draw_band(px, w, h, 7)
        reason = lambda *a, **k: self._reason(*a, **k)       # noqa: E731
        self.assertEqual(reason(bytes(px), 511, 8), "size")
        self.assertEqual(reason(bytes(px), w, h, cell=1), "cell")
        self.assertEqual(reason(b"\x00" * (w * h * 3), w, h), "magic")                 # 全黑
        gray = bytearray(px)
        for y in range(h):
            gray[(y * w + 8) * 3:(y * w + 16) * 3] = b"\x80" * 24                      # 第 1 格发灰
        self.assertEqual(reason(bytes(gray), w, h), "level")
        flipped = bytearray(px)
        for y in range(h):                                                              # 帧号的最低位取反
            p = (y * w + 47 * 8) * 3
            flipped[p:p + 24] = bytes(255 - b for b in flipped[p:p + 24])
        self.assertEqual(reason(bytes(flipped), w, h), "crc")
        self.assertEqual(reason(bytes(px), w, h, origin="bl"), None)                   # 高度正好一格：tl 和 bl 是同一处
        with self.assertRaises(ValueError):
            F.encode(1, "nope")

    def _reason(self, px, w, h, cell=8, origin="tl"):
        try:
            F.decode_band(px, w, h, cell, origin)
        except F.MarkError as e:
            return e.reason
        return None


class EyeMarkTest(unittest.TestCase):
    def test_single_eyes(self):
        for eye in "LR":
            w, h, px = frame(eye)
            got = F.decode_eyes(bytes(px), w, h, [EW, EH])
            self.assertEqual(got["eyes"], eye)
            self.assertEqual(got["parts"][0]["corners"], [1, 2, 3, 4])
        self.assertEqual(F.decode_eye_image(bytes(frame("L")[2]), EW, EH, 0, EW, EH)["green"], 1)
        self.assertEqual(F.decode_eye_image(bytes(frame("R")[2]), EW, EH, 0, EW, EH)["green"], 2)

    def test_whole_link_frame_and_swap(self):
        w, h, px = frame("LR", 5)
        self.assertEqual(F.decode_eyes(bytes(px), w, h, [EW, EH])["eyes"], "LR")     # 标记带不碍事
        w, h, px = frame("RL")
        self.assertEqual(F.decode_eyes(bytes(px), w, h, [EW, EH])["eyes"], "RL")     # 对调读得出来

    def test_mirror_rotation_and_garbage_are_not_an_eye(self):
        w, h, px = frame("L")
        rows = [bytes(px[y * w * 3:(y + 1) * w * 3]) for y in range(h)]
        mirrored = b"".join(b"".join(r[x * 3:x * 3 + 3] for x in range(w - 1, -1, -1)) for r in rows)
        got = F.decode_eyes(mirrored, w, h, [EW, EH])
        self.assertIsNone(got["eyes"])
        self.assertEqual(got["parts"][0]["corners"], [2, 1, 4, 3])
        flipped = b"".join(reversed(rows))                                           # 上下颠倒
        self.assertIsNone(F.decode_eyes(flipped, w, h, [EW, EH])["eyes"])
        self.assertIsNone(F.decode_eyes(b"\x00" * (w * h * 3), w, h, [EW, EH])["eyes"])
        self.assertIsNone(F.decode_eyes(bytes(px), w, h, [EW + 1, EH])["eyes"])     # 宽度不是眼图的整数倍
        # 左眼的底色配右眼的编号：不算任何一只眼
        mixed = bytearray(F.eyemark_image(EW, EH, "R"))
        for i in range(0, len(mixed), 3):
            if mixed[i:i + 3] == b"\xff\x00\x00":
                mixed[i:i + 3] = b"\x00\x00\xff"
        self.assertIsNone(F.decode_eyes(bytes(mixed), EW, EH, [EW, EH])["eyes"])


class RegionTest(unittest.TestCase):
    def test_regions(self):
        w, h, px = frame("LR", 9)
        src = bytes(px)
        left = bytes(F.eyemark_image(EW, EH, "L"))
        right = bytearray(F.eyemark_image(EW, EH, "R"))
        F.draw_band(right, EW, EH, 9, "eyeR", cell=2)                                 # 模型自己写的标记：顶上几行不比
        self.assertEqual(F.region_of(left, EW, EH, src, w, h), "L")
        self.assertEqual(F.region_of(bytes(right), EW, EH, src, w, h), "R")
        self.assertEqual(F.region_of(src, w, h, src, w, h), "full")
        bad = bytearray(left)
        bad[(100 * EW + 5) * 3] ^= 0xFF
        self.assertIsNone(F.region_of(bytes(bad), EW, EH, src, w, h))
        bad = bytearray(left)
        bad[(3 * EW + 5) * 3] ^= 0xFF                                                 # 只动了顶部的标记行
        self.assertEqual(F.region_of(bytes(bad), EW, EH, src, w, h), "L")
        self.assertIsNone(F.region_of(left[:EW * 3 * (EH - 1)], EW, EH - 1, src, w, h))   # 高度不同
        self.assertIsNone(F.region_of(left, EW, EH, src, w, h, skip_rows=EH))

    def test_digest_is_of_the_payload(self):
        self.assertEqual(F.payload_sha256(b""), "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855")


if __name__ == "__main__":
    unittest.main()
