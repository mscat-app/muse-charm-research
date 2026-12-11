"""On-storage formats: ACPT partition table, ACTH image header, NVRS nvram segments.

Parsers are used by the verifier; builders are used only to synthesise test fixtures and the mock eMMC.

ACPT (SDK zephyr/include/partition/partition.h, matches DT param_raw.bin):
  header 16 B: 'ACPT', u16 version, u16 table_size, u16 count, u16 entry_size, 4 reserved
  entry 24 B: name[8], u8 type, u8 file_id, u8 (storage_id<<4 | mirror_id), u8 flag,
              u32 offset, u32 size, u32 file_offset
  CRC: zlib.crc32(table[0:table_size-4]) stored LE at table_size-4.

ACTH (SDK build_boot_image.py image_add_cksum, and fwpatch/tools/validate_ota.py):
  0 'ACTH' 'HTCA', 8 load_addr, 0xc name[8], 0x14 run_addr, 0x18 img_size, 0x1c img_chksum,
  0x20 hdr_chksum, 0x24 u16 header_size, 0x26 u16 ptlv_size, 0x28 u16 tlv_size, 0x2a u16 version, 0x2c flags
  sum32(header[0:header_size]) == 0xffffffff ; sum32(img) + img_chksum == 0xffffffff.
  img_size == 0 means mbrec skips the data check ("app not check", PLAN 0.2).

NVRS (SDK zephyr/drivers/nvram/nvram_config.c):
  segment header 16 B: u32 'NVRS' 0x5253564E, u8 state (0xff valid, 0x5a obsolete), u8 crc, u8 version,
    u8 reserved, u8 seq_id, u8 head_size, u16 seg_size, u8 reserved2[4];
    crc = crc8_maxim(header[6:16]).
  item 8 B + name + data, 16-byte aligned, starting at segment offset 16: u8 magic 'I' 0x49, u8 state,
    u8 crc, u8 hash, u8 reserved, u8 name_size (incl. NUL), u16 data_size;
    hash = (sum(name bytes incl. NUL) & 0xff) ^ 0xa5; crc = crc8_maxim(item[3:8] + name + data).
  Note: the recovery/nvram/tools/nvram_parse.py CRC table (poly 0x07) does not match the SDK (CRC-8/MAXIM);
  this module follows the SDK.
"""
import struct
import zlib

from . import constants as C

# ------------------------------------------------------------------ helpers


def sum32(b):
    n = len(b) // 4
    return sum(struct.unpack_from("<%dI" % n, b)) & 0xFFFFFFFF


def crc8_maxim(data, crc=0):
    """CRC-8/MAXIM (poly 0x31 reflected = 0x8C), init 0, as nvram_config.c calc_crc8."""
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0x8C if crc & 1 else crc >> 1
    return crc


# ------------------------------------------------------------------ ACPT


class AcptError(ValueError):
    pass


def build_acpt(parts=C.DT_PARTITIONS, version=C.ACPT_VERSION, table_size=C.ACPT_TABLE_SIZE, total=0x400):
    """Synthesise an ACPT table (DT layout by default). Bytes after the CRC are a neutral placeholder."""
    t = bytearray(total)
    struct.pack_into("<4sHHHH", t, 0, b"ACPT", version, table_size, len(parts), C.ACPT_ENTRY_SIZE)
    for i, (name, ptype, fid, mirror, storage, flag, off, size, foff) in enumerate(parts):
        o = 16 + i * C.ACPT_ENTRY_SIZE
        t[o:o + 8] = name.encode()[:8].ljust(8, b"\0")
        struct.pack_into("<BBBBIII", t, o + 8, ptype, fid, (storage << 4) | (mirror & 0xF), flag, off, size, foff)
    struct.pack_into("<I", t, table_size - 4, zlib.crc32(bytes(t[:table_size - 4])) & 0xFFFFFFFF)
    t[table_size:table_size + 4] = b"SYNT"            # placeholder, not the vendor FVER block
    return bytes(t)


def parse_acpt(raw):
    """Parse an ACPT table. Returns dict with header fields, entries, crc_stored, crc_calc."""
    if len(raw) < 16 or raw[:4] != b"ACPT":
        raise AcptError("no ACPT magic")
    version, tsz, cnt, esz = struct.unpack_from("<HHHH", raw, 4)
    if esz != C.ACPT_ENTRY_SIZE or tsz < 16 + cnt * esz + 4 or tsz > len(raw):
        raise AcptError("implausible ACPT header (table_size 0x%x, count %d, entry_size %d)" % (tsz, cnt, esz))
    crc_stored = struct.unpack_from("<I", raw, tsz - 4)[0]
    crc_calc = zlib.crc32(bytes(raw[:tsz - 4])) & 0xFFFFFFFF
    entries = []
    for i in range(cnt):
        o = 16 + i * esz
        name = raw[o:o + 8].split(b"\0")[0].decode("latin1")
        ptype, fid, ms, flag, off, size, foff = struct.unpack_from("<BBBBIII", raw, o + 8)
        entries.append({"index": i, "name": name, "type": ptype, "type_name": C.PART_TYPES.get(ptype, str(ptype)),
                        "file_id": fid, "mirror": ms & 0xF, "storage": ms >> 4, "flag": flag,
                        "offset": off, "size": size, "file_offset": foff})
    return {"version": version, "table_size": tsz, "count": cnt, "entries": entries,
            "crc_stored": crc_stored, "crc_calc": crc_calc}


# ------------------------------------------------------------------ ACTH


def build_acth(name, load, run, payload, header_size=0x200, ptlv=0, tlv=0, version=0, flags=0,
               zero_img_size=False):
    """Synthesise an ACTH image with correct sums (test fixtures only)."""
    payload = bytes(payload)
    if len(payload) % 4:
        payload += b"\0" * (4 - len(payload) % 4)
    h = bytearray(header_size)
    h[0:8] = b"ACTHHTCA"
    struct.pack_into("<I", h, 8, load)
    h[0xC:0x14] = name.encode()[:8].ljust(8, b"\0")
    img_size = 0 if zero_img_size else len(payload)
    struct.pack_into("<IIII", h, 0x14, run, img_size, (~sum32(payload)) & 0xFFFFFFFF, 0)
    struct.pack_into("<HHHHI", h, 0x24, header_size, ptlv, tlv, version, flags)
    struct.pack_into("<I", h, 0x20, (~sum32(bytes(h))) & 0xFFFFFFFF)
    return bytes(h) + payload


def check_acth(region):
    """Check an ACTH image at the start of `region`. Returns a dict; 'ok' is the overall verdict."""
    r = {"ok": False, "present": False}
    if len(region) < 0x30 or region[:8] != b"ACTHHTCA":
        lead = region[:4096]
        r["state"] = ("erased-0xff" if lead and lead.count(0xFF) == len(lead) else
                      "zero" if lead and lead.count(0) == len(lead) else "no-acth")
        return r
    r["present"] = True
    load, = struct.unpack_from("<I", region, 8)
    name = region[0xC:0x14].split(b"\0")[0].decode("latin1")
    run, img_size, ick, hck = struct.unpack_from("<IIII", region, 0x14)
    hs, ptlv, tlv = struct.unpack_from("<HHH", region, 0x24)
    r.update(name=name, load=load, run=run, img_size=img_size, header_size=hs, ptlv=ptlv, tlv=tlv)
    if hs < 0x30 or hs % 4 or hs > 0x1000 or hs > len(region):
        r["state"] = "bad-header-size"
        return r
    r["hdr_sum_ok"] = sum32(region[:hs]) == 0xFFFFFFFF
    r["data_checked"] = img_size != 0
    if img_size % 4 or hs + img_size > len(region):
        r["data_sum_ok"] = False
        r["state"] = "img-size-exceeds-partition"
        return r
    r["data_sum_ok"] = (sum32(region[hs:hs + img_size]) + ick) & 0xFFFFFFFF == 0xFFFFFFFF
    r["image_len"] = hs + img_size
    r["ok"] = r["hdr_sum_ok"] and r["data_sum_ok"] and img_size != 0
    r["state"] = "valid" if r["ok"] else ("data-size-zero" if img_size == 0 else "checksum-mismatch")
    return r


# ------------------------------------------------------------------ NVRS

NVRS_MAGIC = 0x5253564E
ITEM_MAGIC = 0x49
NVRS_SCAN_STEP = 0x1000          # NVRAM_ERASE_ALIGN_SIZE


def name_hash(name_with_nul):
    return (sum(name_with_nul) & 0xFF) ^ 0xA5


def build_nvrs_segment(items, seg_size=0x1000, seq_id=1, state=0xFF):
    """Synthesise one NVRS segment. items: list of (name, value_bytes, item_state)."""
    seg = bytearray(b"\xff" * seg_size)
    hdr = bytearray(16)
    struct.pack_into("<IBBBBBBH", hdr, 0, NVRS_MAGIC, state, 0, 1, 0, seq_id & 0xFF, 16, seg_size & 0xFFFF)
    hdr[5] = crc8_maxim(hdr[6:16])
    seg[0:16] = hdr
    o = 16
    for name, value, st in items:
        nm = name.encode() + b"\0"
        it = bytearray(8)
        struct.pack_into("<BBBBBBH", it, 0, ITEM_MAGIC, 0xFF, 0, name_hash(nm), 0, len(nm), len(value))
        it[2] = crc8_maxim(bytes(it[3:8]) + nm + bytes(value))
        it[1] = st
        body = bytes(it) + nm + bytes(value)
        if o + len(body) > seg_size:
            raise ValueError("segment full")
        seg[o:o + len(body)] = body
        o += (len(body) + 15) & ~15
    return bytes(seg)


def parse_nvram_region(region):
    """Scan a region for NVRS segments. Returns a summary without any item values."""
    segs = []
    starts = [so for so in range(0, len(region) - 16 + 1, NVRS_SCAN_STEP)
              if struct.unpack_from("<I", region, so)[0] == NVRS_MAGIC]
    for k, so in enumerate(starts):
        magic, state, crc, ver, _res, seq, hsz, ssz = struct.unpack_from("<IBBBBBBH", region, so)
        seg = {"offset": so, "state": state, "version": ver, "seq_id": seq, "head_size": hsz, "seg_size": ssz,
               "hdr_crc_ok": crc8_maxim(region[so + 6:so + 16]) == crc, "items": []}
        # seg_size is a u16: a 64 KiB segment stores 0. Then items run to the next segment or the region end.
        nxt = starts[k + 1] if k + 1 < len(starts) else len(region)
        end = min(len(region), so + ssz) if ssz else nxt
        o = so + (((hsz + 15) & ~15) if hsz else 16)
        while o + 8 <= end:
            im, ist, icrc, ih, _r, nl, dl = struct.unpack_from("<BBBBBBH", region, o)
            if region[o:o + 8] == b"\xff" * 8:
                break                                           # empty: end of items
            if im != ITEM_MAGIC or nl == 0 or o + 8 + nl + dl > end:
                seg["items"].append({"offset": o - so, "status": "INVALID"})
                break
            nm = region[o + 8:o + 8 + nl]
            val = region[o + 8 + nl:o + 8 + nl + dl]
            ok_hash = name_hash(nm) == ih
            ok_crc = crc8_maxim(region[o + 3:o + 8] + nm + val) == icrc
            status = {0xFF: "VALID", 0x5A: "OBSOLETE"}.get(ist, "BADSTATE")
            seg["items"].append({"offset": o - so, "name": nm.split(b"\0")[0].decode("latin1"), "status": status,
                                 "data_size": dl, "hash_ok": ok_hash, "crc_ok": ok_crc})
            o += (8 + nl + dl + 15) & ~15
        segs.append(seg)
    return segs
