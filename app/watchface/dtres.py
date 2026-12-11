#!/usr/bin/env python3
"""Minimal parser / packer for DT "Sb@*O2GG" clock resource files (gen_clock V3 layout).

Independent re-implementation written for offline analysis. Usage:
  python -I dtres.py dump FILE            -> print layers
  python -I dtres.py roundtrip FILE OUT   -> parse + repack, report byte equality
  python -I dtres.py recompress FILE OUT  -> parse, decode every chunk, re-LZ4 it, repack

Layout: 32-byte BE header [magic8, clock_id, thumb_start, thumb_len, img_start, img_len, layer_start]
then [thumb chunk][img section][z section][layer data].  Layer refs to the img section are
section-relative offsets; refs to the z section are ABSOLUTE file offsets.
"""
from __future__ import annotations
import io, struct, sys, json
import lz4.block

MAGIC = b"Sb@*O2GG"
IMG_TYPES = {3, 9, 71, 72, 73, 74, 75}
INTERVAL_DT = {52, 59, 130}
BPP = {71: 4, 72: 3, 73: 2, 74: 2}


# ---------------------------------------------------------------- chunks
def chunk_hdr(c: bytes):
    t, comp = c[0], c[1]
    plen = c[2] | c[3] << 8 | c[4] << 16
    h = c[5] | (c[6] & 0x0F) << 8
    w = (c[6] >> 4) | c[7] << 4
    return t, comp, plen, w, h


def make_chunk_hdr(t, comp, plen, w, h, clen=0):
    # bytes 8..11 = LE length of the LZ4 body when compressed (0 for raw), 12..15 = 0
    return bytes([t, comp, plen & 255, (plen >> 8) & 255, (plen >> 16) & 255,
                  h & 255, ((h >> 8) & 0x0F) | ((w & 0x0F) << 4), (w >> 4) & 255]) + struct.pack("<II", clen, 0)


def chunk_payload(c: bytes) -> bytes:
    t, comp, plen, w, h = chunk_hdr(c)
    body = c[16:]
    return lz4.block.decompress(body, uncompressed_size=plen) if comp else body[:plen]


def valid_chunk(c: bytes) -> bool:
    if len(c) < 17:
        return False
    t, comp, plen, w, h = chunk_hdr(c)
    if t not in IMG_TYPES or comp not in (0, 1) or c[12:16] != b"\0" * 4:
        return False
    clen = struct.unpack_from("<I", c, 8)[0]
    if clen != (len(c) - 16 if comp else 0):
        return False
    try:
        p = chunk_payload(c)
    except Exception:
        return False
    if len(p) != plen:
        return False
    if t == 75:
        return plen == 1024 + w * h
    if t in BPP:
        return plen == w * h * BPP[t]
    if t == 9:
        return p[:2] == b"\xff\xd8"
    return True


def chunk_to_image(c: bytes):
    from PIL import Image
    t, comp, plen, w, h = chunk_hdr(c)
    p = chunk_payload(c)
    if t == 75:
        pal = p[:1024]
        im = Image.frombytes("P", (w, h), p[1024:1024 + w * h])
        rgba = bytearray()
        for i in range(256):
            b, g, r, a = pal[4 * i:4 * i + 4]
            rgba += bytes((r, g, b, a))
        im.putpalette(bytes(rgba), rawmode="RGBA")
        return im.convert("RGBA")
    if t == 71:
        return Image.frombytes("RGBA", (w, h), p, "raw", "BGRA")
    if t in (72, 73, 74):
        out = bytearray()
        step = BPP[t]
        for i in range(0, w * h * step, step):
            v = p[i] | p[i + 1] << 8
            if t == 74:
                a = 255 if v & 0x8000 else 0
                r, g, b = (v >> 10) & 31, (v >> 5) & 31, v & 31
                out += bytes((r * 255 // 31, g * 255 // 31, b * 255 // 31, a))
            else:
                a = p[i + 2] if t == 72 else 255
                r, g, b = (v >> 11) & 31, (v >> 5) & 63, v & 31
                out += bytes((r * 255 // 31, g * 255 // 63, b * 255 // 31, a))
        return Image.frombytes("RGBA", (w, h), bytes(out))
    if t in (9, 3):
        return Image.open(io.BytesIO(p)).convert("RGBA")
    raise ValueError(t)


def image_to_chunk75(im, compress=True) -> bytes:
    """Encode a PIL image as img_type 75 (BGRA palette[256] + 8-bit indices), LZ4 block."""
    im = im.convert("RGBA")
    w, h = im.size
    colors = im.getcolors(256)
    if colors is not None:  # lossless: build exact palette
        pal = [c for _, c in colors]
        idx = {c: i for i, c in enumerate(pal)}
        pix = bytes(idx[c] for c in im.getdata())
    else:
        q = im.quantize(256, method=2)  # fastoctree supports RGBA
        flat = q.getpalette(rawmode="RGBA")[:1024]
        pal = [tuple(flat[i:i + 4]) for i in range(0, len(flat), 4)]
        pix = q.tobytes()
    pal = (pal + [(0, 0, 0, 0)] * 256)[:256]
    payload = b"".join(bytes((b, g, r, a)) for r, g, b, a in pal) + pix
    body = lz4.block.compress(payload, store_size=False) if compress else payload
    return make_chunk_hdr(75, 1 if compress else 0, len(payload), w, h, len(body) if compress else 0) + body


# ---------------------------------------------------------------- file model
class Ref:
    __slots__ = ("sec", "seg")  # sec: 'img'|'z', seg index into that section's segment list

    def __init__(self, sec, seg):
        self.sec, self.seg = sec, seg


def parse(data: bytes) -> dict:
    if data[:8] != MAGIC:
        raise ValueError("bad magic")
    cid, ts, tl, ist, il, ls = struct.unpack_from(">6I", data, 8)
    if ts != 32 or ist != ts + tl:
        raise ValueError("unexpected layout")
    zs = ist + il
    layer = data[ls:]
    secs = {"img": (ist, il), "z": (zs, ls - zs)}

    # pass 1: walk layer data, collect refs as (sec, rel_off, len)
    pos = 0
    raw_layers = []

    def rd():
        nonlocal pos
        v = struct.unpack_from(">i", layer, pos)[0]
        pos += 4
        return v

    def as_ref(off, ln):
        if ln <= 16:
            return None
        if 0 <= off and off + ln <= il:
            sec, rel = "img", off
        elif zs <= off and off + ln <= ls:
            sec, rel = "z", off - zs
        else:
            return None
        base = secs[sec][0]
        if not valid_chunk(data[base + rel: base + rel + ln]):
            return None
        return (sec, rel, ln)

    while pos < len(layer):
        L = {"drawType": rd(), "dataType": rd()}
        if L["dataType"] in INTERVAL_DT:
            L["interval"] = rd()
        if L["dataType"] == 112:
            L["area_num"] = [rd(), rd()]  # observed: [first_layer, last_layer] (1-based)
        L["alignType"], L["x"], L["y"], L["num"] = rd(), rd(), rd(), rd()
        items = []
        dt = L["drawType"]
        for i in range(L["num"]):
            if dt in (10, 15, 21):
                p0, p1, off, ln = rd(), rd(), rd(), rd()
                r = as_ref(off, ln)
                if r is None:
                    raise ValueError(f"bad hand ref at layer {len(raw_layers)}")
                items.append({"pivot": [p0, p1], "ref": r})
                continue
            if dt == 55 and i == 2:
                s = layer[pos:pos + 30]
                pos += 30
                items.append({"str30": s.rstrip(b"\0").decode()})
                continue
            v = rd()
            if pos + 4 <= len(layer):
                ln = struct.unpack_from(">i", layer, pos)[0]
                r = as_ref(v, ln)
                if r is not None:
                    pos += 4
                    items.append({"ref": r})
                    continue
            items.append(v)
        L["items"] = items
        raw_layers.append(L)
    if pos != len(layer):
        raise ValueError("layer data not consumed exactly")

    # pass 2: segment sections into referenced chunks + opaque gaps
    segs = {}
    index = {}
    for sec, (base, size) in secs.items():
        cuts = sorted({(r[1], r[2]) for L in raw_layers for it in L["items"]
                       if isinstance(it, dict) and "ref" in it for r in [it["ref"]] if r[0] == sec})
        out, p = [], 0
        for off, ln in cuts:
            if off < p:
                raise ValueError("overlapping refs")
            if off > p:
                out.append({"kind": "gap", "bytes": data[base + p: base + off]})
            index[(sec, off, ln)] = len(out)
            out.append({"kind": "chunk", "bytes": data[base + off: base + off + ln]})
            p = off + ln
        if p < size:
            out.append({"kind": "gap", "bytes": data[base + p: base + size]})
        segs[sec] = out
    for L in raw_layers:
        for it in L["items"]:
            if isinstance(it, dict) and "ref" in it:
                r = it["ref"]
                it["ref"] = Ref(r[0], index[r])
    return {"clock_id": cid, "thumb": data[ts:ts + tl], "segs": segs, "layers": raw_layers}


def pack(m: dict) -> bytes:
    thumb = m["thumb"]
    img = b"".join(s["bytes"] for s in m["segs"]["img"])
    z = b"".join(s["bytes"] for s in m["segs"]["z"])
    ts = 32
    ist = ts + len(thumb)
    zs = ist + len(img)
    ls = zs + len(z)
    offs = {}
    for sec, base in (("img", 0), ("z", zs)):  # z refs are absolute file offsets
        p = base
        for i, s in enumerate(m["segs"][sec]):
            offs[(sec, i)] = (p, len(s["bytes"]))
            p += len(s["bytes"])
    lay = bytearray()
    P = lambda v: lay.extend(struct.pack(">i", v))
    for L in m["layers"]:
        P(L["drawType"]); P(L["dataType"])
        if L["dataType"] in INTERVAL_DT:
            P(L["interval"])
        if L["dataType"] == 112:
            for v in L["area_num"]:
                P(v)
        for k in ("alignType", "x", "y"):
            P(L[k])
        P(len(L["items"]))
        for it in L["items"]:
            if isinstance(it, int):
                P(it)
            elif "str30" in it:
                lay.extend(it["str30"].encode().ljust(30, b"\0")[:30])
            else:
                if "pivot" in it:
                    P(it["pivot"][0]); P(it["pivot"][1])
                o, n = offs[(it["ref"].sec, it["ref"].seg)]
                P(o); P(n)
    hdr = MAGIC + struct.pack(">6I", m["clock_id"], ts, len(thumb), ist, len(img), ls)
    return hdr + thumb + img + z + bytes(lay)


def describe(m):
    out = []
    for i, L in enumerate(m["layers"]):
        refs = [it["ref"] for it in L["items"] if isinstance(it, dict) and "ref" in it]
        ints = [it for it in L["items"] if isinstance(it, int)]
        strs = [it["str30"] for it in L["items"] if isinstance(it, dict) and "str30" in it]
        sizes = sorted({chunk_hdr(m["segs"][r.sec][r.seg]["bytes"])[3:5] for r in refs})
        types = sorted({chunk_hdr(m["segs"][r.sec][r.seg]["bytes"])[0] for r in refs})
        extra = "".join(f" {k}={L[k]}" for k in ("interval", "area_num") if k in L)
        out.append(f"L{i:02d} draw={L['drawType']} data={L['dataType']}{extra} align={L['alignType']} "
                   f"xy=({L['x']},{L['y']}) num={L['num']} imgs={len(refs)} t={types} ints={ints} {strs} sizes={sizes[:3]}{'..' if len(sizes) > 3 else ''}")
    return "\n".join(out)


if __name__ == "__main__":
    cmd, src = sys.argv[1], sys.argv[2]
    data = open(src, "rb").read()
    m = parse(data)
    if cmd == "dump":
        print(f"clock_id=0x{m['clock_id']:08x} base={m['clock_id'] & 0xFFFF} res_prefix=0x{(m['clock_id'] >> 16) & 0xFF:02x} internal={bool(m['clock_id'] >> 31)}")
        print(describe(m))
    elif cmd == "roundtrip":
        out = pack(m)
        open(sys.argv[3], "wb").write(out)
        print(src, "len", len(data), len(out), "IDENTICAL" if out == data else "DIFFERENT")
    elif cmd == "recompress":
        # decode every chunk and re-encode with python-lz4 (same img_type, same header)
        same = diff = 0
        for sec in ("img", "z"):
            for s in m["segs"][sec]:
                if s["kind"] != "chunk":
                    continue
                c = s["bytes"]
                t, comp, plen, w, h = chunk_hdr(c)
                if not comp:
                    continue
                body = lz4.block.compress(chunk_payload(c), store_size=False)
                newc = make_chunk_hdr(t, comp, plen, w, h, len(body)) + body
                if newc == c:
                    same += 1
                else:
                    diff += 1
                s["bytes"] = newc
        out = pack(m)
        open(sys.argv[3], "wb").write(out)
        m2 = parse(out)
        ok = describe(m2) == describe(m)
        print(src, f"chunks re-LZ4 identical={same} different={diff}; file {'IDENTICAL' if out == data else 'DIFFERENT'} "
                   f"({len(data)}->{len(out)}); structure {'MATCHES' if ok else 'MISMATCH'}")
