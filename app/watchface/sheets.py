#!/usr/bin/env python3
"""Render contact sheets for DT clock res files. usage: python -I sheets.py OUTDIR FILE..."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from PIL import Image, ImageDraw
import dtres

out = sys.argv[1]
os.makedirs(out, exist_ok=True)
CHK = 8


def checker(w, h):
    im = Image.new("RGBA", (w, h), (40, 40, 40, 255))
    d = ImageDraw.Draw(im)
    for y in range(0, h, CHK):
        for x in range(0, w, CHK):
            if (x // CHK + y // CHK) % 2:
                d.rectangle([x, y, x + CHK - 1, y + CHK - 1], fill=(60, 60, 60, 255))
    return im


def tile(im, box):
    im = im.copy()
    im.thumbnail((box, box))
    bg = checker(*im.size)
    bg.alpha_composite(im)
    return bg


thumbs = []
for path in sys.argv[2:]:
    name = os.path.basename(path)
    m = dtres.parse(open(path, "rb").read())
    th = dtres.chunk_to_image(m["thumb"])
    thumbs.append((name, th))
    # unique images with first-use label, in layer order
    seen, tiles = set(), []
    for li, L in enumerate(m["layers"]):
        refs = [it["ref"] for it in L["items"] if isinstance(it, dict) and "ref" in it]
        anim = L["dataType"] in dtres.INTERVAL_DT
        for k, r in enumerate(refs):
            key = (r.sec, r.seg)
            if key in seen:
                continue
            seen.add(key)
            if anim and k % max(1, len(refs) // 8) and k != len(refs) - 1:
                continue  # sample long animations (8 frames) to keep sheets readable
            c = m["segs"][r.sec][r.seg]["bytes"]
            t, _, _, w, h = dtres.chunk_hdr(c)
            tiles.append((f"L{li} d{L['dataType']} #{k}", f"{w}x{h} t{t}", dtres.chunk_to_image(c)))
    B, cols = 110, 10
    rows = (len(tiles) + cols - 1) // cols
    W = 368 + 20 + cols * (B + 6)
    H = max(448 + 40, rows * (B + 30) + 40)
    sheet = Image.new("RGBA", (W, H), (20, 20, 20, 255))
    d = ImageDraw.Draw(sheet)
    d.text((4, 4), f"{name}  clock_id=0x{m['clock_id']:08x}  layers={len(m['layers'])} unique_imgs={len(seen)}  (thumbnail upscaled)", fill="white")
    sheet.alpha_composite(th.resize((368, int(368 * th.height / th.width))), (4, 24))
    for i, (lab, lab2, im) in enumerate(tiles):
        x = 368 + 20 + (i % cols) * (B + 6)
        y = 24 + (i // cols) * (B + 30)
        t = tile(im, B)
        sheet.alpha_composite(t, (x, y))
        d.text((x, y + B + 2), lab, fill=(255, 220, 120))
        d.text((x, y + B + 14), lab2, fill=(170, 170, 170))
    sheet.convert("RGB").save(os.path.join(out, f"{name}.png"))

# overview
cols = 7
tw, th_ = 210, 253
rows = (len(thumbs) + cols - 1) // cols
ov = Image.new("RGB", (cols * (tw + 10) + 10, rows * (th_ + 30) + 10), (20, 20, 20))
d = ImageDraw.Draw(ov)
for i, (n, im) in enumerate(thumbs):
    x, y = 10 + (i % cols) * (tw + 10), 10 + (i // cols) * (th_ + 30)
    ov.paste(im.convert("RGB").resize((tw, th_)), (x, y))
    d.text((x, y + th_ + 4), n, fill="white")
ov.save(os.path.join(out, "_overview_thumbnails.png"))
print("ok", len(thumbs))
