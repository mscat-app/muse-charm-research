"""Synthetic fixtures generated at run time: a fake eMMC image and a fake loader.

No vendor bytes are copied. The ACPT table is rebuilt from the DT partition list in constants.py (public
metadata; it reproduces this unit's CRC 0x6250FCAA). ACTH images, nvram items and all payloads are
pseudo-random or made-up values.
"""
import random
import struct

from . import constants as C
from . import formats as F

FAKE_SECRET_VALUES = {            # obviously fake values, used to test that values are never printed
    "BT_MAC": b"F0F1F2F3F4F5",
    "yzl_auth": b"FAKE-AUTH-TOKEN-0123456789",
    "BT_CFO_VAL": b"\x11\x22",
}


def build_fake_loader(size=0x3000, seed=7):
    """A loader-shaped blob: leopard reset bytes and entry literals, random filler. Never runs anywhere."""
    rnd = random.Random(seed)
    b = bytearray(rnd.randbytes(size))
    b[0:4] = bytes.fromhex("8f488546")
    struct.pack_into("<III", b, C.LOADER_SP_LITERAL_OFF, C.LOADER_SP, C.SCB_VTOR, C.LOADER_VTOR)
    return bytes(b)


def build_fake_lark_loader(size=0x3000, seed=8):
    b = bytearray(build_fake_loader(size, seed))
    struct.pack_into("<III", b, C.LOADER_SP_LITERAL_OFF, C.LARK_SP, C.SCB_VTOR, 0x01010100)
    return bytes(b)


def build_fake_app(seed=3, size=0x40000):
    """A fake app.bin: ACTH header 0x200 + random payload, padded to 512 like the real one."""
    rnd = random.Random(seed)
    img = F.build_acth("b", 0x100AE2B9, 0x100AE2B9, rnd.randbytes(size - 0x200 - 0x44), header_size=0x200)
    if len(img) % 512:
        img += b"\0" * (512 - len(img) % 512)
    return img


def build_fake_mbrec(seed=4):
    rnd = random.Random(seed)
    return F.build_acth("mbrec", C.LOADER_LOAD_ADDR, C.LOADER_LOAD_ADDR + 0x39, rnd.randbytes(0x1204),
                        header_size=0x38, tlv=0x216)


def build_image(size=0x500000, seed=1, rec="valid", app=None, mbrec=None, nvram=True, acpt=True,
                corrupt_nvram_item=False):
    """Return a bytearray eMMC image with DT layout.

    rec: "valid" | "empty" | "badsum" for fw0_rec.
    app / mbrec: bytes to place at fw0_sys / fw0_boot (default: synthetic).
    """
    rnd = random.Random(seed)
    img = bytearray(size)
    # background: logbuf/coredump random text-ish, gaps zero
    img[0xA0000:0xC0000] = rnd.randbytes(0x20000)
    if acpt:
        t = F.build_acpt()
        img[C.ACPT_OFFSET:C.ACPT_OFFSET + len(t)] = t
        img[C.ACPT_MIRROR_OFFSET:C.ACPT_MIRROR_OFFSET + len(t)] = t
    mb = mbrec if mbrec is not None else build_fake_mbrec(seed + 10)
    img[0x8000:0x8000 + len(mb)] = mb
    img[0x20000:0x20000 + len(mb)] = mb
    if rec != "empty":
        r = bytearray(F.build_acth("recovery", 0x11000000, 0x11000200, rnd.randbytes(0x30000), header_size=0x200))
        if rec == "badsum":
            r[0x300] ^= 0xFF
        img[0x28000:0x28000 + len(r)] = r
    else:
        img[0x28000:0xA0000] = b"\xff" * 0x78000
    a = app if app is not None else build_fake_app(seed + 20)
    img[0xD2000:0xD2000 + len(a)] = a
    # make the rest of fw0_sys look like code so that decoy reads have content
    img[0xD2000 + len(a):0x3C0000] = rnd.randbytes(0x3C0000 - 0xD2000 - len(a))
    img[0x3C0000:0x3D0000] = rnd.randbytes(0x10000)
    if nvram:
        img[0x3D0000:0x480000] = b"\xff" * 0xB0000
        fac = F.build_nvrs_segment([("BT_MAC", FAKE_SECRET_VALUES["BT_MAC"], 0xFF),
                                    ("BT_CFO_VAL", FAKE_SECRET_VALUES["BT_CFO_VAL"], 0xFF),
                                    ("BARO_HW_OFFSET", b"\x00\x10", 0xFF)], seq_id=1)
        img[0x3D0000:0x3D0000 + len(fac)] = fac
        rw = F.build_nvrs_segment([("BT_NAME", b"FAKE WATCH", 0xFF),
                                   ("yzl_auth", FAKE_SECRET_VALUES["yzl_auth"], 0xFF),
                                   ("FW_VERS", b"0.0.0", 0x5A), ("FW_VERS", b"0.0.1", 0xFF)], seq_id=3)
        img[0x400000:0x400000 + len(rw)] = rw
        us = bytearray(F.build_nvrs_segment([("mag_cal_data", rnd.randbytes(24), 0xFF),
                                             ("OTA_BP", b"\x01" * 8, 0xFF)], seq_id=9))
        if corrupt_nvram_item:
            us[16 + 8 + 2] ^= 0x01                      # flip a byte inside the first item name
        img[0x440000:0x440000 + len(us)] = us
    return img
