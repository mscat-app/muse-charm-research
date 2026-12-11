"""Builds a Muse watch face for the DT Ultra 4 Pro (368x448) in the vendor's
"Sb@*O2GG" clock format, from the same sprites the watch app uses.

  normal face  Clock<ID>_res : Muse breathing and blinking (JPEG frame
               animation, like the built-in face 4652) with the time on top
  always-on    IC<ID>_res    : the dim line drawing of Muse and a grey clock
               (black background, few lit pixels, like the built-in IC faces)

Layer recipes copied from built-in faces:
  draw=20 data=52 interval=ms  image sequence (frame animation), JPEG frames
  draw=3  data=14              "HH:MM" from 11 images: 0..9 and ':'
  draw=0  data=0               a still image

Custom faces must use an id from 50000 to 65534 (firmware check) and keep
bit 31 of clock_id clear (bit 31 marks built-in faces); 0x09 is the 368x448
resolution prefix. How the watch picks up a face copied over USB is still
being tested (see docs/08_watchface_format.md).

Run (python with pillow + lz4):
  python -I make_muse_face.py <muse-app dir> <out dir> [id]
"""
import io
import json
import math
import os
import sys

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dtres  # noqa: E402

W, H = 368, 448
RES_PREFIX = 0x09
FONT = "/System/Library/Fonts/ヒラギノ丸ゴ ProN W4.ttc"


def clock_id(base):
    if not 50000 <= base <= 65534:
        raise SystemExit("custom face id must be 50000..65534")
    return (RES_PREFIX << 16) | base


def jpeg_chunk(im, quality=82):
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "JPEG", quality=quality, subsampling=2, progressive=False, optimize=False)
    p = buf.getvalue()
    return dtres.make_chunk_hdr(9, 0, len(p), im.width, im.height, 0) + p


def digits(height, color, colon_w=None):
    """11 images: 0..9 and ':' of the same height, rounded font."""
    f = ImageFont.truetype(FONT, int(height * 1.15))
    out = []
    for ch in "0123456789:":
        bb = f.getbbox("0" if ch != ":" else ":")
        w = (bb[2] - bb[0]) + 6 if ch != ":" else (colon_w or (bb[2] - bb[0]) + 10)
        im = Image.new("RGBA", (w, height), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        tb = f.getbbox(ch)
        x = (w - (tb[2] - tb[0])) // 2 - tb[0]
        y = (height - (f.getbbox("0")[3] - f.getbbox("0")[1])) // 2 - f.getbbox("0")[1]
        d.text((x, y), ch, font=f, fill=color)
        out.append(im)
    return out


class Sprites:
    def __init__(self, app):
        self.dir = os.path.join(app, "src", "assets", "muse")
        self.map = json.load(open(os.path.join(app, "src", "assets", "sprites.json")))["layers"]

    def img(self, name):
        return Image.open(os.path.join(self.dir, name + ".png")).convert("RGBA")

    def muse(self, eyes="open", mouth="smile", breath=0.0, look=0):
        """Muse standing (300x280 frame) with the given face."""
        frame = self.img("body_idle")
        face = Image.new("RGBA", frame.size, (0, 0, 0, 0))
        fi = self.map["face_idle"]
        for part in (f"idle_eyes_{eyes}", f"idle_mouth_{mouth}"):
            face.alpha_composite(self.img(part), (fi["x"] + look, fi["y"]))
        frame.alpha_composite(face)
        if breath:      # a soft breath: a little taller and narrower, feet fixed
            w, h = frame.size
            nh, nw = round(h * (1 + breath)), round(w * (1 - breath * 0.5))
            b = frame.resize((nw, nh), Image.LANCZOS)
            frame = Image.new("RGBA", (w, h + 8), (0, 0, 0, 0))
            frame.alpha_composite(b, ((w - nw) // 2, h + 8 - nh - 4 + 4))
        return frame


def normal_face(sp, base, frames=24, interval=150):
    bg = (0, 0, 0, 255)
    pics = []
    for k in range(frames):
        t = k / frames
        breath = 0.018 * (0.5 - 0.5 * math.cos(2 * math.pi * t))
        eyes = {16: "half", 17: "closed", 18: "half"}.get(k, "open")
        look = {6: -2, 7: -3, 8: -3, 9: -2}.get(k, 0)
        m = sp.muse(eyes=eyes, breath=breath, look=look)
        s = 1.12
        m = m.resize((round(m.width * s), round(m.height * s)), Image.LANCZOS)
        f = Image.new("RGBA", (W, H), bg)
        f.alpha_composite(m, ((W - m.width) // 2, H - m.height - 6))
        pics.append(f)
    dig = digits(78, (255, 244, 230, 255), colon_w=22)
    time_w = 4 * dig[0].width + dig[10].width
    thumb = pics[0].copy()
    d = ImageDraw.Draw(thumb)
    x = (W - time_w) // 2
    for ch in "10:09":
        im = dig[10 if ch == ":" else int(ch)]
        thumb.alpha_composite(im, (x, 26)); x += im.width
    thumb = thumb.resize((210, 253), Image.LANCZOS)
    layers = [
        {"drawType": 20, "dataType": 52, "interval": interval, "alignType": 0, "x": 0, "y": 0,
         "imgs": [jpeg_chunk(p) for p in pics]},
        {"drawType": 3, "dataType": 14, "alignType": 0, "x": (W - time_w) // 2, "y": 26,
         "imgs": [dtres.image_to_chunk75(i) for i in dig]},
    ]
    return build(clock_id(base), thumb, layers), pics, thumb


def aod_face(sp, base):
    """Black background, the line drawing of Muse low on the screen, grey time."""
    bg = Image.new("RGBA", (W, H), (0, 0, 0, 255))
    line = sp.img("aod_muse")
    s = 1.5
    line = line.resize((round(line.width * s), round(line.height * s)), Image.LANCZOS)
    bg.alpha_composite(line, ((W - line.width) // 2, H - line.height - 34))
    dig = digits(70, (112, 110, 106, 255), colon_w=20)
    time_w = 4 * dig[0].width + dig[10].width
    thumb = bg.copy()
    x = (W - time_w) // 2
    for ch in "10:09":
        im = dig[10 if ch == ":" else int(ch)]
        thumb.alpha_composite(im, (x, 96)); x += im.width
    thumb = thumb.resize((210, 253), Image.LANCZOS)
    layers = [
        {"drawType": 0, "dataType": 0, "alignType": 0, "x": 0, "y": 0, "imgs": [dtres.image_to_chunk75(bg)]},
        {"drawType": 3, "dataType": 14, "alignType": 0, "x": (W - time_w) // 2, "y": 96,
         "imgs": [dtres.image_to_chunk75(i) for i in dig]},
    ]
    return build(clock_id(base), thumb, layers), thumb


def build(cid, thumb, layers):
    """Lay the chunks into the img section and write the layer table (gen_clock V3)."""
    segs = {"img": [], "z": []}
    model_layers = []
    for L in layers:
        items = []
        for c in L.pop("imgs"):
            items.append({"ref": dtres.Ref("img", len(segs["img"]))})
            segs["img"].append({"kind": "chunk", "bytes": c})
        L["items"] = items
        L["num"] = len(items)
        model_layers.append(L)
    m = {"clock_id": cid, "thumb": dtres.image_to_chunk75(thumb), "segs": segs, "layers": model_layers}
    data = dtres.pack(m)
    back = dtres.parse(data)            # must read back the same way the firmware layout does
    assert dtres.describe(back) == dtres.describe(m), "layer table does not read back"
    return data


def main():
    app, out = sys.argv[1], sys.argv[2]
    base = int(sys.argv[3]) if len(sys.argv) > 3 else 50000
    os.makedirs(out, exist_ok=True)
    sp = Sprites(app)
    data, pics, thumb = normal_face(sp, base)
    open(os.path.join(out, f"Clock{base}_res"), "wb").write(data)
    aod, athumb = aod_face(sp, base)
    open(os.path.join(out, f"IC{base}_res"), "wb").write(aod)
    # previews for people
    pics[0].convert("RGB").save(os.path.join(out, "preview_normal.png"))
    pics[0].save(os.path.join(out, "preview_normal.gif"), save_all=True, append_images=pics[1:],
                 duration=150, loop=0)
    athumb.convert("RGB").save(os.path.join(out, "preview_aod_thumb.png"))
    print(f"Clock{base}_res {len(data)} bytes, IC{base}_res {len(aod)} bytes -> {out}")


if __name__ == "__main__":
    main()
