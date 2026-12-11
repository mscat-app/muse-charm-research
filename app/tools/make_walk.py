"""Makes Muse's walking frames and back view from the standing sprite.

There is only a front photo, so:
  walk  the legs and arms are moved by a smooth warp (no cut lines): one leg
        lifts while the opposite arm swings out, and the other way round
  back  the face opening of the hood is filled with fur taken from the chest
        (mirrored, colour-matched, soft edges), so Muse is seen from behind;
        the same warp makes the back-view walking frames

Writes into src/assets/muse/: body_walka, body_walkb (front, left / right foot
up), body_back (standing, from behind), body_backa, body_backb (walking away).
The geometry below is measured on body_idle.png (300x280).

Run:  python -I make_walk.py <muse-app dir>
"""
import os
import sys

import numpy as np
from PIL import Image, ImageFilter
from scipy import ndimage

ROOT = sys.argv[1]
M = os.path.join(ROOT, "src", "assets", "muse")

SHOULDER_L, SHOULDER_R = (84, 128), (216, 128)    # arm pivots
ARM_SPLIT = 26          # arms are the parts farther than this from the shoulder line inward
LEG_TOP = 236           # legs start below the hem of the body
LEG_L, LEG_R = 114, 186 # leg centres
OPENING = (90, 28, 212, 114)  # the face opening of the hood with its rim (x0, y0, x1, y1)
CHEST_Y = 124          # plain fur below the head, used as texture
LIFT = 13               # px a foot lifts
SWING = 15              # degrees an arm swings


def smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0, 1)
    return t * t * (3 - 2 * t)


def warp(img, lift_l, lift_r, arm_l, arm_r):
    """Moves feet up by lift_* px and rotates arms by arm_* degrees (+ = outward)."""
    a = np.asarray(img.convert("RGBA")).astype(np.float32) / 255
    h, w = a.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    sy, sx = yy.copy(), xx.copy()

    # legs: below the hem, each leg's own column band
    below = smoothstep(LEG_TOP - 10, LEG_TOP + 6, yy)
    for cx, lift in ((LEG_L, lift_l), (LEG_R, lift_r)):
        band = np.exp(-((xx - cx) / 26.0) ** 2)
        sy += lift * below * band          # sample from lower down = the foot moves up

    # arms: outside the torso, from the shoulder down
    for (px, py), ang, side in ((SHOULDER_L, arm_l, -1), (SHOULDER_R, arm_r, 1)):
        outward = smoothstep(0, ARM_SPLIT, side * (xx - px) + ARM_SPLIT * 0.4)
        down = smoothstep(py - 10, py + 20, yy)
        wgt = outward * down
        t = np.radians(ang) * side          # outward for both sides
        c, s = np.cos(-t), np.sin(-t)
        rx, ry = xx - px, yy - py
        srcx = px + c * rx - s * ry
        srcy = py + s * rx + c * ry
        sx += wgt * (srcx - xx)
        sy += wgt * (srcy - yy)

    # premultiplied sampling, so edges stay clean
    pm = a.copy()
    pm[:, :, :3] *= pm[:, :, 3:4]
    out = np.stack([ndimage.map_coordinates(pm[:, :, k], [sy, sx], order=1, mode="constant") for k in range(4)], -1)
    al = out[:, :, 3:4]
    out[:, :, :3] = np.where(al > 1e-4, out[:, :, :3] / np.maximum(al, 1e-4), 0)
    return Image.fromarray((np.clip(out, 0, 1) * 255).astype(np.uint8))


def back_view(front):
    """Seen from behind there is no face opening. The opening and its rim are
    refilled: fur texture (fine detail) from the chest, laid over the colour and
    shading of the hood around it (broad detail), so no seam shows."""
    from PIL import ImageDraw
    a = np.asarray(front.convert("RGBA")).astype(np.float32)
    h, w = a.shape[:2]
    m = Image.new("L", (w, h), 0)
    ImageDraw.Draw(m).rounded_rectangle(OPENING, radius=34, fill=255)
    m = np.asarray(m.filter(ImageFilter.GaussianBlur(5))).astype(np.float32) / 255
    rgb = a[:, :, :3]
    # broad colour/shading inside the opening, estimated from the hood around it
    keep = (1 - m) * (a[:, :, 3] > 200)
    num = np.stack([ndimage.gaussian_filter(rgb[:, :, k] * keep, 14) for k in range(3)], -1)
    den = ndimage.gaussian_filter(keep, 14)[:, :, None]
    broad = num / np.maximum(den, 1e-3)
    # fine fur texture: the chest, mirrored, shifted onto the opening
    x0, y0, x1, y1 = OPENING
    cw, ch = x1 - x0 + 20, y1 - y0 + 20
    cx0 = 150 - cw // 2
    chest = rgb[CHEST_Y:CHEST_Y + ch, cx0:cx0 + cw][:, ::-1]
    detail = chest - np.stack([ndimage.gaussian_filter(chest[:, :, k], 4) for k in range(3)], -1)
    fill = broad.copy()
    fill[y0 - 10:y1 + 10, x0 - 10:x1 + 10] += detail * 1.1
    mm = m[:, :, None]
    a[:, :, :3] = rgb * (1 - mm) + fill * mm
    out = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8)).transpose(Image.FLIP_LEFT_RIGHT)
    # a touch darker overall: the far side of Muse
    sh = Image.new("RGBA", out.size, (40, 30, 20, 0))
    sh.putalpha(Image.fromarray((np.asarray(out)[:, :, 3] * 0.07).astype(np.uint8)))
    out.alpha_composite(sh)
    return out


def main():
    front = Image.open(os.path.join(M, "body_idle.png")).convert("RGBA")
    back = back_view(front)
    frames = {
        "body_walka": warp(front, LIFT, 0, -SWING * 0.4, SWING),
        "body_walkb": warp(front, 0, LIFT, SWING, -SWING * 0.4),
        "body_back": back,
        "body_backa": warp(back, LIFT, 0, -SWING * 0.4, SWING),
        "body_backb": warp(back, 0, LIFT, SWING, -SWING * 0.4),
    }
    for name, im in frames.items():
        im.save(os.path.join(M, name + ".png"), optimize=True)
    print("wrote", ", ".join(frames))


if __name__ == "__main__":
    main()
