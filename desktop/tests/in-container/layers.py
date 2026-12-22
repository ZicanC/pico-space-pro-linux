#!/usr/bin/env python3
# SPDX-License-Identifier: BSL-1.0
"""Does the runtime draw composition layers as the OpenXR specification says? layers.c shows scenes, a picture of the output
is taken of each, and the colour of many of its points is worked out here from the text of the specification: the shapes of
quads, cylinders and equirect2 layers, blending in linear light, XR_KHR_composition_layer_color_scale_bias. The shell needs
that for its animations and for the surroundings (docs/05-shell.md 3.11, 6.6).

    layers.py PROGRAM RESULTS       in a session with sway and the runtime (container-layers.sh)

One line PASS or FAIL for each scene; the exit code is 0 when all pass. Standard library only.
"""
import json, math, os, subprocess, sys, time

OUTPUT, W, H = "HEADLESS-1", 3552, 3840     # both eyes side by side
STEP, NEAR, TOL = 40, 2, 5                  # between two points; how far around a point all has to be of one colour; of 255
MARK = (512, 8)                             # the band with the number of the frame, at the lower left

LIN = [((c / 255 + 0.055) / 1.055) ** 2.4 if c > 10 else c / 255 / 12.92 for c in range(256)]


def encode(v):
    return round(255 * (12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055))


def turn(q, v):
    x, y, z, w = q
    tx, ty, tz = 2 * (y * v[2] - z * v[1]), 2 * (z * v[0] - x * v[2]), 2 * (x * v[1] - y * v[0])
    return (v[0] + w * tx + y * tz - z * ty, v[1] + w * ty + z * tx - x * tz, v[2] + w * tz + x * ty - y * tx)


def back(q):
    return (-q[0], -q[1], -q[2], q[3])


def both(a, b):
    return (*[a[3] * b[i] + a[i] * b[3] + a[(i + 1) % 3] * b[(i + 2) % 3] - a[(i + 2) % 3] * b[(i + 1) % 3] for i in range(3)],
            a[3] * b[3] - a[0] * b[0] - a[1] * b[1] - a[2] * b[2])


def about(axis, deg):
    s = math.sin(math.radians(deg) / 2)
    return (*[s if i == axis else 0.0 for i in range(3)], math.cos(math.radians(deg) / 2))


class Image:
    """Cells of one colour each, so that a point does not depend on how the runtime filters."""

    def __init__(self, cols, rows, cell, color):
        self.cols, self.rows, self.w, self.h = cols, rows, cols * cell, rows * cell
        self.cells = [[color(i, j) for i in range(cols)] for j in range(rows)]
        self.bytes = b"".join(b"".join(bytes(c) * cell for c in row) * cell for row in self.cells)


class Layer:
    def __init__(self, kind, image, alpha="opaque", scaled=None, pos=(0, 0, 0), ori=(0, 0, 0, 1), rows=None, **shape):
        self.kind, self.image, self.alpha, self.scaled, self.pos, self.ori, self.shape = kind, image, alpha, scaled, pos, ori, shape
        self.rows = rows or (0, image.rows)     # of cells

    def line(self, number):
        s, cell = self.shape, self.image.h // self.image.rows
        extra = {"quad": lambda: (s["w"], s["h"]), "cylinder": lambda: (s["r"], s["angle"], s["ratio"]), "projection": lambda: (),
                 "equirect2": lambda: (s["r"], s["wide"], s["upper"], s["lower"], self.rows[0] * cell, (self.rows[1] - self.rows[0]) * cell)}
        color = ("scaled", *self.scaled[0], *self.scaled[1]) if self.scaled else ("plain",)
        return " ".join(map(str, (self.kind, number, self.alpha, *color, *self.pos, *self.ori, *extra[self.kind]())))

    def place(self, o, d, screen):
        """Where a ray meets it: 0 ... 1 to the right and down in the part of the image that is used, or None."""
        s = self.shape
        if self.kind == "projection":
            return screen
        o, d = turn(back(self.ori), [a - b for a, b in zip(o, self.pos)]), turn(back(self.ori), d)
        if self.kind == "quad":
            if d[2] >= 0:   # from behind it cannot be seen
                return None
            t = -o[2] / d[2]
            u, v = (o[0] + t * d[0]) / s["w"] + 0.5, 0.5 - (o[1] + t * d[1]) / s["h"]
            return (u, v) if t > 0 and 0 <= u <= 1 and 0 <= v <= 1 else None
        if s["r"]:          # the eyes are inside of the sphere or the cylinder
            i = (0, 1, 2) if self.kind == "equirect2" else (0, 2)
            a, b, c = sum(d[k] ** 2 for k in i), sum(o[k] * d[k] for k in i), sum(o[k] ** 2 for k in i) - s["r"] ** 2
            t = (-b + math.sqrt(b * b - a * c)) / a
            p = [x + t * y for x, y in zip(o, d)]
        else:
            p = d
        lon = math.atan2(p[0], -p[2])
        if self.kind == "cylinder":
            u, v = lon / s["angle"] + 0.5, 0.5 - p[1] / (s["r"] * s["angle"] / s["ratio"])
        else:
            u, v = lon / s["wide"] + 0.5, (s["upper"] - math.atan2(p[1], math.hypot(p[0], p[2]))) / (s["upper"] - s["lower"])
        return (u, v) if 0 <= u <= 1 and 0 <= v <= 1 else None

    def cell(self, o, d, screen):
        """The cell of the image that is seen; "between" where the filter mixes it with the next one."""
        at = self.place(o, d, screen)
        if at is None:
            return None
        x, y, size = at[0] * self.image.cols, self.rows[0] + at[1] * (self.rows[1] - self.rows[0]), self.image.w / self.image.cols
        if size * min(x % 1, -x % 1, y % 1, -y % 1) < 1 or self.kind == "cylinder" and at[0] > .99:
            return "between"    # or on the last 361st of a cylinder, which the runtime leaves out
        return int(x), int(y)

    def light(self, cell):
        """Premultiplied linear colour and alpha of what the layer puts on the ones before it."""
        *rgb, a = self.image.cells[cell[1]][cell[0]]
        rgb, a = [LIN[c] for c in rgb], 1.0 if self.alpha == "opaque" else a / 255
        if self.alpha == "premultiplied":
            rgb = [c / a if a else 0.0 for c in rgb]
        if self.scaled:
            *rgb, a = [min(max(c * s + b, 0.0), 1.0) for c, s, b in zip((*rgb, a), *self.scaled)]
        return [c * a for c in rgb], a


def premultiplied(c):
    return (*[encode(LIN[x] * c[3] / 255) for x in c[:3]], c[3])


def colors(i, j):
    return 30 + 28 * i, 30 + 28 * j, 40 + (i * 37 + j * 91) % 200, (0, 70, 140, 255)[(i + 2 * j) % 4]


def scenes():
    grey = Image(1, 1, 16, lambda i, j: (90, 110, 130, 255))
    straight = Image(8, 8, 16, colors)
    pre = Image(8, 8, 16, lambda i, j: premultiplied(colors(i, j)))
    world = Image(32, 16, 32, lambda i, j: (30 + 7 * i, 30 + 14 * j, 40 + (i * 37 + j * 91) % 200, (255, 255, 180)[(i + j) % 3]))
    images = [grey, straight, pre, world]
    ground = Layer("quad", grey, pos=(0, 0, -5), w=24, h=24)

    ways = [(pre, "premultiplied", None), (straight, "straight", None), (straight, "opaque", None),
            (pre, "premultiplied", ((1, 1, 1, .5), (0, 0, 0, 0))), (straight, "straight", ((1, 1, 1, .5), (0, 0, 0, 0))),
            (straight, "opaque", ((1, 1, 1, .5), (0, 0, 0, 0))), (pre, "premultiplied", ((.45, .45, .45, 1), (0, 0, 0, 0))),
            (straight, "straight", ((.6, .7, .8, .7), (0, 0, 0, 0))), (pre, "premultiplied", ((1, 1, 1, 1), (.3, -.1, .1, 0))),
            (straight, "straight", ((1, 1, 1, 1), (0, 0, 0, .25))), (pre, "premultiplied", ((3, 3, 3, 1.5), (0, 0, 0, 0))),
            (straight, "opaque", ((.5, .5, .5, .8), (.2, 0, 0, 0)))]
    quads = [ground] + [Layer("quad", im, al, sc, pos=(-.6 + .4 * (n % 4), .4 - .4 * (n // 4), -1.1), ori=about(1, 12 - 8 * (n % 4)), w=.36, h=.36)
                        for n, (im, al, sc) in enumerate(ways)]
    half, tilted = math.pi / 2, both(about(1, 20), about(0, 10))
    whole = dict(r=0, wide=2 * math.pi)
    ahead = both(about(1, 15), about(0, -90))   # its upper pole is in front, 15 degrees to the left
    fade = ((1, 1, 1, .6), (0, 0, 0, 0))

    def rings(*borders):    # rows of the picture around the pole, as the shell shows the surroundings
        return [(dict(rows=(a, b), upper=half - math.pi * a / 16, lower=half - math.pi * b / 16)) for a, b in zip(borders, borders[1:])]
    return images, [
        ("quads", quads),
        ("sky", [ground, Layer("equirect2", world, "straight", ori=tilted, rows=(0, 8), upper=half, lower=0, **whole)]),
        ("floor", [ground, Layer("equirect2", world, "premultiplied", fade, ori=tilted, rows=(9, 16), upper=-math.pi / 16, lower=-half, **whole)]),
        ("band", [ground, Layer("equirect2", world, "straight", fade, pos=(.3, .1, -.2), ori=tilted, r=2.5, wide=1.4, upper=.5, lower=-.2)]),
        ("ahead", [ground] + [Layer("equirect2", world, al, sc, ori=ahead, **whole, **ring)
                              for al, sc, ring in zip(("opaque", "straight", "opaque"), (None, fade, fade), rings(0, 2, 3, 5))]),
        ("behind", [ground, Layer("equirect2", world, ori=both(about(1, 180), about(0, -90)), **whole, **rings(10, 16)[0])]),
        ("cylinder", [ground, Layer("cylinder", straight, "straight", ((.8, .8, .8, .6), (0, 0, 0, .1)), pos=(0, 0, .3), ori=about(0, 8), r=1.6, angle=1.2, ratio=1.5)]),
        ("alone", [Layer("projection", straight)]),
        ("alone-half", [Layer("projection", straight, "opaque", ((1, 1, 1, .5), (0, 0, 0, 0)))]),
    ]


class Picture:
    def __init__(self, path):
        data = open(path, "rb").read()
        head = data.split(b"\n", 3)
        assert head[0] == b"P6" and head[1].split() == [b"%d" % W, b"%d" % H], head[:3]
        self.px = head[3]

    def at(self, x, y):
        p = 3 * (y * W + x)
        return tuple(self.px[p:p + 3])


def compare(picture, layers, views):
    """-> (points compared, how many of them show each layer, the worst ones)"""
    eye, n, seen, bad = W // 2, 0, [0] * len(layers), []
    for e, view in enumerate(views):
        l, r, u, d = (math.tan(a) for a in view["fov"])

        def cells(x, y):
            s = ((x + .5) / eye, (y + .5) / H)
            ray = turn(view["ori"], (l + s[0] * (r - l), u - s[1] * (u - d), -1.0))
            return [layer.cell(view["pos"], ray, s) for layer in layers]
        for y in range(STEP // 2, H, STEP):
            for x in range(STEP // 2, eye, STEP):
                if e == 0 and x < MARK[0] + NEAR and y >= H - MARK[1] - NEAR:
                    continue
                there = cells(x, y)
                if "between" in there or any(cells(x + a, y + b) != there for a, b in ((-NEAR, -NEAR), (NEAR, -NEAR), (-NEAR, NEAR), (NEAR, NEAR))):
                    continue
                rgb = [0.0] * 3
                for i, (layer, cell) in enumerate(zip(layers, there)):
                    if cell:
                        own, a = layer.light(cell)
                        rgb = [o + c * (1 - a) for o, c in zip(own, rgb)]
                        seen[i] += 1
                want, got = tuple(encode(min(c, 1.0)) for c in rgb), picture.at(e * eye + x, y)
                n += 1
                if max(abs(a - b) for a, b in zip(want, got)) > TOL:
                    bad.append((max(abs(a - b) for a, b in zip(want, got)), e, x, y, want, got, there))
    return n, seen, sorted(bad, reverse=True)


def main():
    program, res = sys.argv[1:]
    images, todo = scenes()
    lines = []
    for i, im in enumerate(images):
        with open("/tmp/layers-%d.rgba" % i, "wb") as f:
            f.write(im.bytes)
        lines.append("image %d %d %s" % (im.w, im.h, f.name))
    for name, layers in todo:
        lines += ["scene " + name] + [layer.line(images.index(layer.image)) for layer in layers]
    with open(res + "/scenes.txt", "w") as f:
        f.write("\n".join(lines) + "\n")
    p = subprocess.Popen([program, f.name], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    views = json.loads(p.stdout.readline())
    marks = lambda: open(res + "/monado.log").read().count("PSL frame mark: frame")
    failed = 0
    for name, layers in todo:
        line = p.stdout.readline()
        assert line == "SHOWN %s\n" % name, line
        n = marks()
        while marks() < n + 3:      # frames that the runtime has begun since then
            time.sleep(.1)
        ppm = "%s/%s.ppm" % (res, name)
        subprocess.run(["grim", "-t", "ppm", "-o", OUTPUT, ppm], check=True)
        p.stdin.write("\n")
        p.stdin.flush()
        n, seen, bad = compare(Picture(ppm), layers, views)
        # Every layer has to be seen: a small quad is met by a few dozen points, half of them are not near an edge.
        ok = not bad and min(seen) >= 20
        failed += not ok
        print("%s  %-11s %5d points, %d wrong, least of a layer %d%s" % (
            "PASS" if ok else "FAIL", name, n, len(bad), min(seen),
            "".join("\n        by %d: eye %d at %d,%d is %s, not %s  %s" % (b[0], *b[1:4], b[5], b[4], b[6]) for b in bad[:4])), flush=True)
        if ok:
            os.remove(ppm)
    print("RESULT container-layers %s pass=%d fail=%d" % ("FAIL" if failed else "PASS", len(todo) - failed, failed))
    sys.exit(1 if failed or p.wait(20) else 0)


if __name__ == "__main__":
    main()
