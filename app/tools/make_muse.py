"""Builds the watch sprites for Muse from the owner's own photos of their Muse.

Inputs (tools/photos/, cut out with tools/lift.swift, macOS Vision):
  idle.png   front view, arms down, eyes open: the everyday Muse (the right arm
             held a flag, so it was replaced by the mirrored left arm)
  wave.png   waving, eyes open (shown when Muse is called)
  happy.png  waving and laughing (shown when tapped / when an answer is done)
  work.png   at the laptop with headphones (shown while it works on something)
  close.png  close-up, belly to head (when Muse comes right up to the glass)

Outputs (src/assets/muse/ + src/assets/sprites.json):
  body_<pose>        poses in one 300x280 frame, feet on one baseline
                     (close-up: its own screen-sized box)
  <face>_eyes_* / <face>_mouth_*   for the idle, work and close faces: the
                     photo's own eyes and smile cut out (the face beneath is
                     filled in), plus drawn variants in the same colour and
                     line weight: blink, sleepy, happy, wide, glances, yawn,
                     talk...
  body_sleep         derived: the everyday Muse lying down, eyes closed
  work_paw           the paw on the keyboard, moved to make it type
  props              z, heart, tear, sweat, ... placed relative to the face

Run:  python -I make_muse.py <muse-app dir>
"""
import json
import math
import os
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFilter
from scipy import ndimage

ROOT = sys.argv[1]
SRC = os.path.join(ROOT, "tools", "photos")
OUT = os.path.join(ROOT, "src", "assets", "muse")

FW, FH = 300, 280          # sprite frame for the stage poses
MH = 268                   # Muse's standing height in the frame
BASE = FH - 4              # feet baseline
SCREEN_W, SCREEN_H = 368, 448
SS = 4                     # supersampling for drawn parts
EYE_KINDS = ("open", "half", "closed", "happy", "wide", "up", "down", "left", "right")
MOUTH_KINDS = ("smile", "laugh", "yawn", "talk1", "talk2", "o")


# ---------------------------------------------------------------- helpers

def load(name):
    im = Image.open(os.path.join(SRC, name)).convert("RGBA")
    return im.crop(im.getbbox())


def lum(a):
    return a[..., 0] * 0.299 + a[..., 1] * 0.587 + a[..., 2] * 0.114


def fur_pixels(a):
    r, b = a[..., 0], a[..., 2]
    return (a[..., 3] > 200) & (r > 150) & (r - b > 5) & (r - b < 90) & (lum(a) > 140)


def match_colours(im, ref):
    """Shift a photo's colours toward the everyday photo, measured on fur only."""
    a = np.asarray(im, np.float32).copy(); r = np.asarray(ref, np.float32)
    ma, mr = fur_pixels(a), fur_pixels(r)
    for c in range(3):
        sa, sr = a[..., c][ma], r[..., c][mr]
        k = np.clip(sr.std() / (sa.std() + 1e-6), 0.7, 1.4)
        a[..., c] = (a[..., c] - sa.mean()) * k + sr.mean()
    a[..., :3] = np.clip(a[..., :3], 0, 255)
    return Image.fromarray(a.astype(np.uint8))


def diffuse_fill(a, hole, iters=160):
    """Fill `hole` from its surroundings by repeated neighbour averaging."""
    a = a.copy(); known = ~hole & (a[..., 3] > 200)
    for _ in range(iters):
        acc = np.zeros(a.shape[:2] + (3,), np.float32); cnt = np.zeros(a.shape[:2], np.float32)
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            k = np.roll(np.roll(known, dy, 0), dx, 1)
            acc += np.roll(np.roll(a[..., :3], dy, 0), dx, 1) * k[..., None]; cnt += k
        upd = hole & ~known & (cnt > 0)
        a[upd, :3] = acc[upd] / cnt[upd, None]
        known = known | upd
    a[hole, 3] = 255
    return a


def S(*v):
    return [round(x * SS) for x in v]


def find_eyes(a):
    """The two bead eyes: round dark blobs of similar size side by side."""
    m = (lum(a) < 70) & (a[..., 3] > 200)
    lab, n = ndimage.label(m)
    blobs = []
    for i, sl in enumerate(ndimage.find_objects(lab), 1):
        mm = lab == i
        area = int(mm.sum()); h = sl[0].stop - sl[0].start; w = sl[1].stop - sl[1].start
        if area < 12 or not (0.55 < w / h < 1.6):
            continue
        if area / (math.pi * (max(w, h) / 2) ** 2) < 0.45:
            continue
        cy, cx = ndimage.center_of_mass(mm)
        blobs.append({"mask": mm, "area": area, "cx": cx, "cy": cy})
    best = None
    for i in range(len(blobs)):
        for j in range(i + 1, len(blobs)):
            p, q = blobs[i], blobs[j]
            dist = abs(p["cx"] - q["cx"])
            if dist < 15 or abs(p["cy"] - q["cy"]) > 0.3 * dist or not (0.45 < p["area"] / q["area"] < 2.2):
                continue
            score = p["area"] + q["area"]
            if best is None or score > best[0]:
                best = (score, sorted((p, q), key=lambda b: b["cx"]))
    return best[1]


class Face:
    """Eyes and mouth of one photo: cut-outs of the real ones + drawn variants."""

    def __init__(self, name, img):
        self.name = name
        a = np.asarray(img, np.float32)
        self.W, self.H = img.size
        eyes = find_eyes(a)
        self.eye_c = [(e["cx"], e["cy"]) for e in eyes]
        self.r_eye = math.sqrt(np.mean([e["area"] for e in eyes]) / math.pi) + 0.9
        (x0, y0), (x1, y1) = self.eye_c
        es = x1 - x0; self.es = es
        # the smile: dark ink in the window below and between the eyes
        yy, xx = np.mgrid[0:self.H, 0:self.W]
        win = (xx > x0 + es * 0.15) & (xx < x1 - es * 0.15) & (yy > (y0 + y1) / 2 + self.r_eye * 0.8) & \
              (yy < (y0 + y1) / 2 + es * 0.5) & (a[..., 3] > 200)
        face_l = np.median(lum(a)[win])
        ink = win & (lum(a) < face_l - 35)
        lab, n = ndimage.label(ink)
        if n > 1:                                   # keep the main stroke
            sizes = ndimage.sum(ink, lab, range(1, n + 1)); ink = lab == (np.argmax(sizes) + 1)
        ys, xs = np.nonzero(ink)
        self.m_w = xs.max() - xs.min() + 1
        self.line = max(1.5, ink.sum() / self.m_w)
        self.mc = ((xs.max() + xs.min()) / 2, ys.mean())
        sel = (lum(a) < 45) & (a[..., 3] > 240) & ndimage.binary_dilation(eyes[0]["mask"] | eyes[1]["mask"], iterations=1)
        self.ink = tuple(int(v) for v in (a[..., :3][sel].mean(0) if sel.any() else (28, 18, 16))) + (255,)
        hole = eyes[0]["mask"] | eyes[1]["mask"] | ink
        hole = ndimage.binary_dilation(hole, iterations=3) & (a[..., 3] > 200)
        self.blank = diffuse_fill(a, hole)
        bg_l = lum(self.blank)
        # the photo's own open eyes, with highlights, soft round edge
        eo = np.zeros((self.H, self.W, 4), np.float32)
        for cx, cy in self.eye_c:
            al = np.clip(self.r_eye + 0.5 - np.hypot(xx - cx, yy - cy), 0, 1)
            eo[..., :3] += a[..., :3] * al[..., None]
            eo[..., 3] = np.maximum(eo[..., 3], al * 255)
        eo[..., :3] /= np.maximum(eo[..., 3:4] / 255, 1e-6)
        self.eyes_open = Image.fromarray(np.clip(eo, 0, 255).astype(np.uint8))
        # the smile, separated from the face behind it
        mm = ndimage.binary_dilation(ink, iterations=2)
        al = np.clip((bg_l - lum(a)) / max(1.0, (bg_l - lum(a))[ink].max()), 0, 1) * mm
        sm = np.zeros((self.H, self.W, 4), np.float32); sm[..., :3] = self.ink[:3]; sm[..., 3] = al * 255
        self.mouth_smile = Image.fromarray(sm.astype(np.uint8))
        self.yy, self.xx = yy, xx
        print(f"face {name}: eyes {[(round(x), round(y)) for x, y in self.eye_c]} r {self.r_eye:.1f} "
              f"mouth {round(self.mc[0]), round(self.mc[1])} w {self.m_w} line {self.line:.1f} ink {self.ink[:3]}")

    def canvas(self):
        return Image.new("RGBA", (self.W * SS, self.H * SS), (0, 0, 0, 0))

    def down(self, im):
        return im.resize((self.W, self.H), Image.LANCZOS)

    def eyes(self, kind):
        E, R = self.eye_c, self.r_eye
        if kind == "open":
            return self.eyes_open
        if kind in ("left", "right", "up", "down"):
            k = max(2, round(R * 0.35))
            dx, dy = {"left": (-k, 0), "right": (k, 0), "up": (0, -k), "down": (0, k)}[kind]
            out = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0)); out.alpha_composite(self.eyes_open, (dx, dy))
            return out
        if kind == "wide":
            out = Image.new("RGBA", (self.W, self.H), (0, 0, 0, 0))
            for cx, cy in E:
                piece = self.eyes_open.crop((round(cx - R - 2), round(cy - R - 2), round(cx + R + 2), round(cy + R + 2)))
                piece = piece.resize((round(piece.width * 1.25), round(piece.height * 1.25)), Image.LANCZOS)
                out.alpha_composite(piece, (round(cx - piece.width / 2), round(cy - piece.height / 2)))
            return out
        if kind == "half":
            ea = np.asarray(self.eyes_open, np.float32).copy()
            for cx, cy in E:
                ea[(self.yy < cy - R * 0.05) & (np.hypot(self.xx - cx, self.yy - cy) < R + 2), 3] = 0
            return Image.fromarray(ea.astype(np.uint8))
        im = self.canvas(); d = ImageDraw.Draw(im); w = round(self.line * 1.15 * SS)
        for cx, cy in E:
            r = R + 0.8
            if kind == "closed":
                d.arc(S(cx - r, cy - r * 1.1, cx + r, cy + r * 0.7), 20, 160, fill=self.ink, width=w)
            elif kind == "happy":
                d.arc(S(cx - r, cy - r * 0.6, cx + r, cy + r * 1.3), 200, 340, fill=self.ink, width=w)
        return self.down(im)

    def mouth(self, kind):
        if kind == "smile":
            return self.mouth_smile
        im = self.canvas(); d = ImageDraw.Draw(im)
        x, y = self.mc; hw = self.m_w / 2 * 1.3
        inner = (88, 34, 38, 255); tongue = (226, 112, 118, 255)
        if kind == "laugh":
            box = S(x - hw * 0.95, y - hw * 0.9, x + hw * 0.95, y + hw * 0.95)
            d.chord(box, 0, 180, fill=inner)
            tg = self.canvas(); ImageDraw.Draw(tg).ellipse(S(x - hw * 0.55, y + hw * 0.35, x + hw * 0.55, y + hw * 0.95), fill=tongue)
            clip = Image.new("L", im.size, 0); ImageDraw.Draw(clip).chord(box, 0, 180, fill=255)
            im = Image.alpha_composite(im, Image.composite(tg, Image.new("RGBA", im.size), clip))
        elif kind == "yawn":
            d.ellipse(S(x - hw * 0.6, y - hw * 0.2, x + hw * 0.6, y + hw * 1.3), fill=inner)
            d.ellipse(S(x - hw * 0.38, y + hw * 0.75, x + hw * 0.38, y + hw * 1.2), fill=tongue)
        elif kind == "talk1":
            d.chord(S(x - hw * 0.6, y - hw * 0.45, x + hw * 0.6, y + hw * 0.5), 0, 180, fill=inner)
        elif kind == "talk2":
            d.ellipse(S(x - hw * 0.5, y - hw * 0.25, x + hw * 0.5, y + hw * 0.8), fill=inner)
            d.ellipse(S(x - hw * 0.3, y + hw * 0.4, x + hw * 0.3, y + hw * 0.75), fill=tongue)
        elif kind == "o":
            d.ellipse(S(x - hw * 0.32, y - hw * 0.3, x + hw * 0.32, y + hw * 0.5), fill=inner)
        return self.down(im)

    def save(self, out, layout, offset=(0, 0)):
        """Writes <name>_eyes_* / <name>_mouth_*, cropped to their common box."""
        layers = {f"eyes_{k}": self.eyes(k) for k in EYE_KINDS}
        layers.update({f"mouth_{k}": self.mouth(k) for k in MOUTH_KINDS})
        box = None
        for im in layers.values():
            b = im.getbbox()
            if b:
                box = b if box is None else (min(box[0], b[0]), min(box[1], b[1]), max(box[2], b[2]), max(box[3], b[3]))
        l, t, r, b = box[0] - 2, box[1] - 2, box[2] + 2, box[3] + 2
        for k, im in layers.items():
            im.crop((l, t, r, b)).save(os.path.join(out, f"{self.name}_{k}.png"))
        layout[f"face_{self.name}"] = {"x": l + offset[0], "y": t + offset[1], "w": r - l, "h": b - t}

    def body(self):
        return Image.fromarray(self.blank.astype(np.uint8))


def place(im, fx_target, height=MH, width=None, base=BASE, fx_from=None):
    """Scale and put a pose in the stage frame: bottom on the baseline,
    face centre (or image centre) on fx_target."""
    s = (width / im.width) if width else (height / im.height)
    im = im.resize((round(im.width * s), round(im.height * s)), Image.LANCZOS)
    fx = fx_from(im) if fx_from else im.width / 2
    big = Image.new("RGBA", (FW + 2 * im.width, FH + im.height), (0, 0, 0, 0))
    big.alpha_composite(im, (round(fx_target - fx) + im.width, base))
    return big.crop((im.width, im.height, im.width + FW, im.height + FH))


def face_x(im):
    a = np.asarray(im, np.float32)
    try:
        e = find_eyes(a)
        return (e[0]["cx"] + e[1]["cx"]) / 2
    except TypeError:
        m = (lum(a) < 70) & (a[..., 3] > 200); m[int(a.shape[0] * 0.45):] = False
        return float(np.nonzero(m)[1].mean())


# ---------------------------------------------------------------- props

def draw_props():
    def mk(w, h, fn):
        im = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0)); fn(ImageDraw.Draw(im))
        return im.resize((w, h), Image.LANCZOS)
    ZZZ, YEL, PINK, SWEAT = (160, 186, 255, 255), (255, 213, 74, 255), (255, 128, 160, 255), (140, 200, 255, 255)

    def z(d):
        w = 4 * SS
        d.line(S(4, 4, 26, 4), fill=ZZZ, width=w); d.line(S(26, 4, 4, 28), fill=ZZZ, width=w)
        d.line(S(4, 28, 26, 28), fill=ZZZ, width=w)

    def exclaim(d):
        d.rounded_rectangle(S(4, 2, 18, 40), radius=7 * SS, fill=YEL); d.ellipse(S(3.5, 45, 18.5, 60), fill=YEL)

    def dot(d):
        d.ellipse(S(1, 1, 15, 15), fill=(220, 220, 235, 255))

    def heart(d):
        d.ellipse(S(2, 2, 18, 18), fill=PINK); d.ellipse(S(16, 2, 32, 18), fill=PINK)
        d.polygon([tuple(S(*p)) for p in ((2.5, 12), (31.5, 12), (17, 31))], fill=PINK)

    def sweat(d):
        d.polygon([tuple(S(*p)) for p in ((8, 1), (1, 16), (15, 16))], fill=SWEAT); d.ellipse(S(0.5, 10, 15.5, 25), fill=SWEAT)

    def tear(d):
        d.polygon([tuple(S(*p)) for p in ((5, 1), (1.5, 9), (8.5, 9))], fill=(170, 220, 255, 230))
        d.ellipse(S(1, 5, 9, 15), fill=(170, 220, 255, 230))

    def ring(d):
        d.ellipse(S(2, 2, 290, 290), outline=(127, 211, 255, 200), width=4 * SS)

    return {"z": mk(30, 32, z), "exclaim": mk(22, 62, exclaim), "dot": mk(16, 16, dot), "heart": mk(34, 33, heart),
            "sweat": mk(16, 26, sweat), "tear": mk(10, 16, tear), "ring": mk(292, 292, ring)}


# ---------------------------------------------------------------- main

def main():
    os.makedirs(OUT, exist_ok=True)
    for f in os.listdir(OUT):
        if f.endswith(".png"):
            os.remove(os.path.join(OUT, f))
    layout = {}
    idle_src = load("idle.png")
    FX = FW / 2

    # everyday pose and its face
    idle = place(idle_src, FX, fx_from=face_x)
    f_idle = Face("idle", idle)
    f_idle.save(OUT, layout)
    poses = {"idle": f_idle.body()}

    # waving / laughing: their own faces stay as photographed
    for name in ("wave", "happy"):
        poses[name] = place(match_colours(load(name + ".png"), idle_src), FX, fx_from=face_x)

    # dozing: the everyday Muse sitting down (legs tucked away, the bottom
    # rounded off, a little slumped and tilted), eyes closed
    asleep = Image.alpha_composite(Image.alpha_composite(f_idle.body(), f_idle.eyes("closed")), f_idle.mouth("smile"))
    a = np.asarray(asleep, np.float32).copy()
    bb = asleep.getbbox()
    belly = int(np.nonzero(a[:, round(FX), 3] > 128)[0].max()) + 2      # where the legs part
    m = Image.new("L", asleep.size, 0); md = ImageDraw.Draw(m)
    md.rectangle((0, 0, FW, belly - 30), fill=255)
    md.ellipse((bb[0] + 18, belly - 90, bb[2] - 18, belly + 4), fill=255)
    cut = np.asarray(m.filter(ImageFilter.GaussianBlur(2)), np.float32) / 255
    a[..., 3] *= cut
    boxes = []

    def to_sit(img):
        """The sitting transform; the crop boxes of the first call are reused."""
        im = img.crop(boxes[0] if boxes else img.getbbox())
        if not boxes: boxes.append(img.getbbox())
        im = im.resize((im.width, round(im.height * 0.95)), Image.LANCZOS).rotate(-7, expand=True, resample=Image.BICUBIC)
        b = boxes[1] if len(boxes) > 1 else im.getbbox()
        if len(boxes) == 1: boxes.append(b)
        return im.crop(b)
    sit = to_sit(Image.fromarray(a.astype(np.uint8)))
    poses["sit"] = place(sit, FX + 6, width=sit.width)

    # always-on display: the same dozing Muse as a thin dim line drawing, so
    # the OLED lights only a few pixels. Face edge, closed eyes and smile are
    # drawn in the everyday frame and moved with the same sitting transform;
    # the body edge is taken from the sitting picture itself.
    (ex0, ey0), (ex1, ey1) = f_idle.eye_c
    es, ey = f_idle.es, (ey0 + ey1) / 2
    fm = Image.new("L", (FW, FH), 0)                 # the face: a rounded rectangle
    ImageDraw.Draw(fm).rounded_rectangle((ex0 - 0.55 * es, ey - 0.52 * es, ex1 + 0.55 * es, ey + 0.6 * es),
                                         radius=0.42 * es, fill=255)
    face = np.asarray(fm) > 128
    lines = face & ~ndimage.binary_erosion(face, iterations=2)
    for part in (f_idle.eyes("closed"), f_idle.mouth("smile")):
        lines |= ndimage.binary_dilation(np.asarray(part)[..., 3] > 90, iterations=1)
    la = np.zeros(a.shape, np.uint8); la[..., :3] = 255; la[..., 3] = (lines * 255 * cut).astype(np.uint8)
    face_lines = np.asarray(place(to_sit(Image.fromarray(la)), FX + 6, width=sit.width))[..., 3] > 100
    body_mask = ndimage.binary_fill_holes(np.asarray(poses["sit"])[..., 3] > 128)
    aod = (body_mask & ~ndimage.binary_erosion(body_mask, iterations=2)) | face_lines
    ao = np.zeros(aod.shape + (4,), np.uint8); ao[..., :3] = (150, 146, 140); ao[..., 3] = aod * 255
    ao = Image.fromarray(ao).filter(ImageFilter.GaussianBlur(0.35))
    ao = ao.crop(ao.getbbox()); k = 0.62
    ao.resize((round(ao.width * k), round(ao.height * k)), Image.LANCZOS).save(os.path.join(OUT, "aod_muse.png"))

    # sleeping: the everyday Muse with eyes closed, lying down on its side
    asleep = asleep.crop(asleep.getbbox())
    lying = asleep.rotate(90, expand=True, resample=Image.BICUBIC)        # head to the left
    lying = lying.crop(lying.getbbox())
    poses["sleep"] = place(lying, FX, width=FW - 30)

    # working at the laptop
    work_src = load("work.png")
    s_work = (FW - 4) / work_src.width
    work = place(match_colours(work_src, idle_src), FX, width=FW - 4)
    f_work = Face("work", work)
    f_work.save(OUT, layout)
    poses["work"] = f_work.body()
    # the paw on the keyboard: fur pixels in the hand area, soft edged
    wa = np.asarray(poses["work"], np.float32)
    ox, oy = Image.open(os.path.join(SRC, "work.png")).getbbox()[:2]
    src_box = (276, 258, 334, 318)                  # in the cut-out photo's own pixels
    offx = round(FX - round(work_src.width * s_work) / 2); offy = BASE - round(work_src.height * s_work)
    X0, Y0, X1, Y1 = [round((v - o) * s_work + off) for v, o, off in
                      zip(src_box, (ox, oy, ox, oy), (offx, offy, offx, offy))]
    pm = np.zeros(wa.shape[:2], np.float32); pm[Y0:Y1, X0:X1] = 1
    pm *= fur_pixels(wa)
    pm = np.asarray(Image.fromarray((pm * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.2)), np.float32) / 255
    paw = wa.copy(); paw[..., 3] = wa[..., 3] * pm
    paw_im = Image.fromarray(paw.astype(np.uint8)); pb = paw_im.getbbox()
    paw_im.crop(pb).save(os.path.join(OUT, "work_paw.png"))
    layout["work_paw"] = {"x": pb[0], "y": pb[1], "w": pb[2] - pb[0], "h": pb[3] - pb[1]}

    # close-up: screen-sized, bottom on the screen's bottom edge
    close_src = match_colours(load("close.png"), idle_src)
    cw = 352; s = cw / close_src.width
    close = close_src.resize((cw, round(close_src.height * s)), Image.LANCZOS)
    cx0, cy0 = (SCREEN_W - cw) // 2, SCREEN_H - close.height
    f_close = Face("close", close)
    f_close.save(OUT, layout, offset=(cx0, cy0))
    f_close.body().save(os.path.join(OUT, "close_body.png"))
    layout["close_body"] = {"x": cx0, "y": cy0, "w": close.width, "h": close.height}

    for name, im in poses.items():
        im.save(os.path.join(OUT, f"body_{name}.png"))

    # props, relative to the everyday face
    props = draw_props()
    top = BASE - MH
    (ex0, ey), (ex1, _) = f_idle.eye_c; fx = (ex0 + ex1) / 2; es = ex1 - ex0
    anchors = {
        "tear": ("tear", ex1 + f_idle.r_eye, ey + 1),
        "sweat": ("sweat", fx + es * 1.15, top + 8),
        "heart": ("heart", fx + es * 1.05, top - 14),
        "z1": ("z", fx + es * 0.9, top + 14), "z2": ("z", fx + es * 0.9 + 30, top - 20), "z3": ("z", fx + es * 0.9 + 60, top - 54),
        "exclaim": ("exclaim", fx + es * 1.2, top - 40),
        "dot1": ("dot", fx + es * 0.95, top - 4), "dot2": ("dot", fx + es * 1.25, top - 18), "dot3": ("dot", fx + es * 1.55, top - 32),
        "ring": ("ring", FW / 2, BASE - MH / 2),
    }
    # z's for the lying pose: above the head on the left
    sl = poses["sleep"].getbbox()
    anchors.update({"sz1": ("z", sl[0] + 36, sl[1] - 6), "sz2": ("z", sl[0] + 66, sl[1] - 40), "sz3": ("z", sl[0] + 96, sl[1] - 74)})
    for inst, (kind, cx, cy) in anchors.items():
        im = props[kind]
        p = os.path.join(OUT, kind + ".png")
        if not os.path.exists(p):
            im.save(p)
        layout[inst] = {"x": round(cx - im.width / 2), "y": round(cy - im.height / 2), "w": im.width, "h": im.height}
    with open(os.path.join(ROOT, "src", "assets", "sprites.json"), "w") as f:
        json.dump({"frame": {"w": FW, "h": FH}, "layers": layout}, f, indent=1)

    # app icon: Muse's face on a dark round tile
    full = Image.alpha_composite(Image.alpha_composite(f_idle.body(), f_idle.eyes_open), f_idle.mouth_smile)
    side = round(es * 2.6)
    crop = full.crop((round(fx - side / 2), round(ey - side * 0.5), round(fx + side / 2), round(ey + side * 0.5)))
    tile = Image.new("RGBA", (120 * SS, 120 * SS), (0, 0, 0, 0))
    ImageDraw.Draw(tile).ellipse((0, 0, 120 * SS - 1, 120 * SS - 1), fill=(40, 52, 78, 255))
    tile = tile.resize((120, 120), Image.LANCZOS)
    cm = Image.new("L", (112, 112), 0); ImageDraw.Draw(cm).ellipse((0, 0, 111, 111), fill=255)
    c = crop.resize((112, 112), Image.LANCZOS)
    c.putalpha(Image.fromarray((np.asarray(c.getchannel("A"), np.float32) * np.asarray(cm, np.float32) / 255).astype(np.uint8)))
    tile.alpha_composite(c, (4, 4))
    tile.save(os.path.join(ROOT, "src", "assets", "icon.png"))

    # preview sheet: the stage poses, plus the close-up on a screen
    def face_on(base, face, eyes, mouth, off=(0, 0)):
        im = base.copy(); b = layout[f"face_{face}"]
        for part in (f"{face}_eyes_{eyes}", f"{face}_mouth_{mouth}"):
            im.alpha_composite(Image.open(os.path.join(OUT, part + ".png")), (b["x"] - off[0], b["y"] - off[1]))
        return im
    tiles = [face_on(poses["idle"], "idle", "open", "smile"), face_on(poses["idle"], "idle", "closed", "yawn"),
             poses["wave"], poses["happy"], poses["sleep"], face_on(poses["work"], "work", "open", "smile")]
    sheet = Image.new("RGBA", (FW * len(tiles) + SCREEN_W, max(FH, SCREEN_H)), (0, 0, 0, 255))
    for i, t in enumerate(tiles):
        sheet.alpha_composite(t, (i * FW, SCREEN_H - FH))
    scr = Image.new("RGBA", (SCREEN_W, SCREEN_H), (20, 20, 20, 255))
    scr.alpha_composite(face_on(f_close.body(), "close", "open", "smile", off=(cx0, cy0)), (cx0, cy0))
    sheet.alpha_composite(scr, (FW * len(tiles), 0))
    sheet.save(os.path.join(ROOT, "tools", "preview.png"))


if __name__ == "__main__":
    main()
