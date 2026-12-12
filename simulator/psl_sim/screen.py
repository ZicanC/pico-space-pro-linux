"""A screenshot of the display against the eye images the room application submitted.

The screenshot is the link frame the compositor put on the headset output (QEMU screendump).
In the bypass profile the two eye viewports sit side by side, each half the width and the full
height, not rotated (compositor/pkgs/psl-compositor/profiles/hmd-bypass.env; how a bypass
frame is really split between the eyes is an assumption of that profile). The application
submits its layer with the same view poses the compositor displays with, so the runtime's
reprojection is the identity and each eye image is simply scaled into its viewport.
"""
import os

from . import camera, render_ref
from .compare import Report
from .recording import Recording

MARK_BAND = (512, 8)        # the frame number band: bottom-left, this many pixels wide and high


def viewports(w, h):
    return {"L": (0, 0, w // 2, h), "R": (w // 2, 0, w - w // 2, h)}


def _ideal(img, fx, fy, x, y):
    """Pixel (x, y) of the viewport when the eye image is enlarged by (fx, fy) with bilinear
    filtering (sample positions at pixel centres, edges clamped)."""
    w, h, d = img[0], img[1], img[2]
    u = (x + 0.5) / fx - 0.5
    v = (y + 0.5) / fy - 0.5
    i0 = int(u // 1)
    j0 = int(v // 1)
    tu, tv = u - i0, v - j0
    ia, ib = min(max(i0, 0), w - 1), min(max(i0 + 1, 0), w - 1)
    ja, jb = min(max(j0, 0), h - 1), min(max(j0 + 1, 0), h - 1)
    out = []
    for c in range(3):
        top = d[3 * (ja * w + ia) + c] * (1 - tu) + d[3 * (ja * w + ib) + c] * tu
        bot = d[3 * (jb * w + ia) + c] * (1 - tu) + d[3 * (jb * w + ib) + c] * tu
        out.append(int(top * (1 - tv) + bot * tv + 0.5))
    return out


def _near(a, b, tol):
    return abs(a[0] - b[0]) <= tol and abs(a[1] - b[1]) <= tol and abs(a[2] - b[2]) <= tol


def check_screen(rec_dir, run_dir, frame, screenshot, *, tol=8, min_match=0.97, centroid_tol_px=1.0, report=None):
    """Tolerances (fixed before the first run in QEMU):
    - every eye-image pixel is looked up at the centre of its footprint on the screen; at least
      min_match of them must agree within tol per channel (the scaling filter blurs edges);
    - for every object with at least 12 pixels in an eye image, the centroid of its colour on
      the screen must be within centroid_tol_px eye-image pixels of the centroid measured the
      same way on the eye image enlarged to the viewport with bilinear filtering. The expected
      value comes from the eye image alone, never from the screenshot.
      (Until 2026-12-12 the expected value was the centroid of the object's pixels in the eye
      image itself. Where an object is partly covered by another one or carries the white frame,
      the filtered edge colours fall in and out of the colour tolerance unevenly, and that
      measure is off by up to 0.9 pixel on a perfect enlargement; two frames of the long
      recording failed on it. Both measures are still printed; the tolerance is unchanged.)
    - an object the recording says is held must show its complementary colour on the screen, a
      gazed one white frame pixels, a plain one neither.
    """
    rep = report or Report()
    rec = Recording(rec_dir)
    screen = camera.read_ppm(screenshot)
    sw, sh = screen[0], screen[1]
    room = rec.room()
    tracks = camera.object_tracks(rec)
    if frame < 1 or frame > len(tracks):
        rep.fail(f"frame {frame} is not in the recording")
        return rep
    tr = tracks[frame - 1]
    rep.note(f"frame {frame}: screenshot {sw}x{sh}; the recording has gaze on {tr['gaze']}, held {tr['held'] or 'nothing'}")
    seen_states = set()
    for eye, (vx, vy, vw, vh) in viewports(sw, sh).items():
        path = os.path.join(run_dir, "shots", "shot-%06d-%s.ppm" % (frame, eye))
        if not os.path.exists(path):
            rep.fail(f"the run has no eye image for frame {frame} ({eye})")
            continue
        img = camera.read_ppm(path)
        w, h = img[0], img[1]
        fx, fy = vw / w, vh / h
        total = good = 0
        for j in range(h):
            y = vy + int((j + 0.5) * fy)
            for i in range(w):
                x = vx + int((i + 0.5) * fx)
                if x < MARK_BAND[0] and y >= sh - MARK_BAND[1]:
                    continue
                total += 1
                good += _near(camera.pixel(img, i, j), camera.pixel(screen, x, y), tol)
        ratio = good / total if total else 0.0
        (rep.ok if ratio >= min_match else rep.fail)(
            f"eye {eye}: {ratio:.2%} of {total} eye-image pixels are on the screen at their place "
            f"(within {tol} per channel, required {min_match:.0%}; viewport {vw}x{vh} at {vx},{vy}, scale {fx:.2f} x {fy:.2f})")

        for o in room["objects"]:
            state = "held" if o["id"] in tr["held"] else "gazed" if o["id"] == tr["gaze"] else "plain"
            base = o.get("color", render_ref.GREY)
            color = [255 - c for c in base] if state == "held" else base
            shades = [render_ref.shade(color, k) for k in (256, 200, 160, 112)]
            pts = [(i, j) for j in range(h) for i in range(w) if camera.pixel(img, i, j) in shades]
            # The other look of this object (plain colour for a held one, complementary for one
            # that is not held) must not be in the picture.
            other = [render_ref.shade(base if state == "held" else [255 - c for c in base], k) for k in (256, 200, 160, 112)]
            wrong = sum(1 for j in range(h) for i in range(w) if camera.pixel(img, i, j) in other)
            if wrong >= 12:
                rep.fail(f"eye {eye}: {o['id']} should be {state} in this frame but {wrong} pixels show it "
                         f"{'in its ordinary colour' if state == 'held' else 'in the held colour'}")
            if len(pts) < 12:
                continue
            ci = sum(p[0] + 0.5 for p in pts) / len(pts)
            cj = sum(p[1] + 0.5 for p in pts) / len(pts)
            x0 = max(vx, vx + int((min(p[0] for p in pts) - 2) * fx)); x1 = min(vx + vw, vx + int((max(p[0] for p in pts) + 3) * fx))
            y0 = max(vy, vy + int((min(p[1] for p in pts) - 2) * fy)); y1 = min(vy + vh, vy + int((max(p[1] for p in pts) + 3) * fy))
            n = sx = sy = white = 0
            en = ex = ey = 0                # the same measure on the ideal enlargement of the eye image
            for y in range(y0, y1):
                for x in range(x0, x1):
                    px = camera.pixel(screen, x, y)
                    if any(_near(px, s, tol) for s in shades):
                        n += 1
                        sx += x + 0.5
                        sy += y + 0.5
                    elif px[0] > 100 and abs(px[0] - px[1]) <= 3 and abs(px[1] - px[2]) <= 3:
                        white += 1
                    ip = _ideal(img, fx, fy, x - vx, y - vy)
                    if any(_near(ip, s, tol) for s in shades):
                        en += 1
                        ex += x + 0.5
                        ey += y + 0.5
            if n == 0:
                rep.fail(f"eye {eye}: {o['id']} ({state}) is in the eye image but its colour is not on the screen there")
                continue
            odx = ((sx / n - vx) / fx - ci)          # the old measure, printed for reference only
            ody = ((sy / n - vy) / fy - cj)
            if en == 0:
                rep.fail(f"eye {eye}: {o['id']} ({state}): no expected centroid (its colour is not in the enlarged eye image)")
                continue
            dx = (sx / n - ex / en) / fx
            dy = (sy / n - ey / en) / fy
            err = max(abs(dx), abs(dy))
            text = (f"eye {eye}: {o['id']} ({state}) at eye-image ({ci:.1f}, {cj:.1f}), on the screen off by "
                    f"({dx:+.2f}, {dy:+.2f}) eye-image pixels from the enlarged eye image (allowed {centroid_tol_px:g}; "
                    f"against the eye-image centroid, the measure used before: ({odx:+.2f}, {ody:+.2f})); "
                    f"{len(pts)} px in the image, {n} on the screen, {white} white frame px")
            ok = err <= centroid_tol_px
            if state == "gazed" and white == 0:
                ok = False
                text += " - a gazed object must show its white frame"
            if state != "gazed" and white > (x1 - x0) * (y1 - y0) * 0.02:
                ok = False
                text += " - white frame pixels on an object that is not gazed at"
            (rep.ok if ok else rep.fail)(text)
            seen_states.add(state)
    rep.note(f"object states seen on the screen in this frame: {sorted(seen_states) or 'none'}")
    return rep
