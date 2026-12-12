import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from psl import ppmcheck as P  # noqa: E402

W, H = 64, 48
VPS = [{"rect": [0, 0, 32, 48], "colors": ["ff0000", "00ff00", "0000ff", "ffff00"]},
       {"rect": [32, 0, 32, 48], "colors": ["00ffff", "ff00ff", "ffffff", "ff8000"]}]


def image(vps=VPS, w=W, h=H, shift=0, header=None):
    px = bytearray(w * h * 3)
    for vp in vps:
        x0, y0, vw, vh = vp["rect"]
        for qi, col in enumerate(vp["colors"]):
            c = P.parse_color(col)
            for y in range(y0 + (qi // 2) * (vh // 2), y0 + (qi // 2 + 1) * (vh // 2)):
                for x in range(x0 + (qi % 2) * (vw // 2), x0 + (qi % 2 + 1) * (vw // 2)):
                    xx = (x + shift) % w
                    px[(y * w + xx) * 3:(y * w + xx) * 3 + 3] = bytes(c)
    return (header or b"P6\n%d %d\n255\n" % (w, h)) + bytes(px)


class PpmCheckTest(unittest.TestCase):
    def test_pass(self):
        self.assertEqual(P.check_quadrants(image(), [W, H], VPS), [])

    def test_header_with_comment(self):
        self.assertEqual(P.check_quadrants(image(header=b"P6\n# c\n%d %d\n255\n" % (W, H)), [W, H], VPS), [])

    def test_wrong_size(self):
        self.assertIn("尺寸", P.check_quadrants(image(), [W + 1, H], VPS)[0])

    def test_black(self):
        self.assertEqual(P.check_quadrants(b"P6\n%d %d\n255\n" % (W, H) + bytes(W * H * 3), [W, H], VPS), ["截图是全黑的"])

    def test_swapped_eyes(self):
        swapped = [dict(VPS[0], colors=VPS[1]["colors"]), dict(VPS[1], colors=VPS[0]["colors"])]
        self.assertEqual(len(P.check_quadrants(image(swapped), [W, H], VPS)), 8)

    def test_rotated(self):
        rot = [dict(v, colors=[v["colors"][i] for i in (2, 0, 3, 1)]) for v in VPS]
        self.assertTrue(P.check_quadrants(image(rot), [W, H], VPS))

    def test_shifted(self):
        self.assertTrue(P.check_quadrants(image(shift=8), [W, H], VPS))

    def test_off_colour_and_tolerance(self):
        near = [dict(VPS[0], colors=["f80000", "00ff00", "0000ff", "ffff00"]), VPS[1]]
        self.assertEqual(P.check_quadrants(image(near), [W, H], VPS), [])
        far = [dict(VPS[0], colors=["e00000", "00ff00", "0000ff", "ffff00"]), VPS[1]]
        self.assertEqual(len(P.check_quadrants(image(far), [W, H], VPS)), 1)

    def test_bad_files(self):
        self.assertTrue(P.check_quadrants(b"", [W, H], VPS))
        self.assertTrue(P.check_quadrants(b"P5\n1 1\n255\n\0", [1, 1], VPS))
        self.assertTrue(P.check_quadrants(image()[:-5], [W, H], VPS))
        self.assertTrue(P.check_quadrants(image(), [W, H], [{"rect": [0, 0, 999, 9], "colors": ["000000"] * 4}]))


if __name__ == "__main__":
    unittest.main()
