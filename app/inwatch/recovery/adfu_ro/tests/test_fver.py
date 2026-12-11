"""G4 criterion: ACPT part identical, FVER record may differ if self-consistent."""
import struct
import unittest
import zlib

from .. import constants as C
from .. import verify as V
from ..fakeimage import build_image


def put_fver(img, stamp, base=C.ACPT_OFFSET):
    o = base + C.FVER_OFFSET
    rec = b"FVER" + struct.pack("<III", 0x10000, 0x10000, 0) + stamp.ljust(0x20, b"\0")
    img[o:o + len(rec)] = rec
    img[base + C.FVER_CRC_OFFSET:base + C.FVER_CRC_OFFSET + 4] = struct.pack(
        "<I", zlib.crc32(bytes(img[o:base + C.FVER_CRC_OFFSET])))


class FverTest(unittest.TestCase):
    def setUp(self):
        self.img = bytearray(build_image(size=0x100000))
        put_fver(self.img, b"1.00_2509151415")

    def run_verify(self, param_raw):
        rep = V.verify(bytes(self.img), base=0, param_raw=param_raw)
        return rep

    def _status(self, rep):
        return rep.text()

    def test_identical(self):
        p = bytes(self.img[0x10000:0x10400])
        self.assertIn("byte-identical to param_raw.bin (G4 criterion)", self._status(self.run_verify(p)))

    def test_other_stamp_selfconsistent_passes(self):
        other = bytearray(self.img)
        put_fver(other, b"1.00_2602280950")
        txt = self._status(self.run_verify(bytes(other[0x10000:0x10400])))
        self.assertIn("PASS 0x10000+0x2e8: partition table", txt)
        self.assertIn("PASS FVER record differs", txt)
        self.assertIn("1.00_2509151415", txt)

    def test_broken_fver_crc_fails(self):
        other = bytearray(self.img)
        put_fver(other, b"1.00_2602280950")
        p = bytes(other[0x10000:0x10400])
        self.img[0x10000 + C.FVER_CRC_OFFSET] ^= 1
        self.assertIn("FAIL FVER record", self._status(self.run_verify(p)))

    def test_table_difference_fails(self):
        p = bytearray(self.img[0x10000:0x10400])
        p[0x40] ^= 1
        self.assertIn("FAIL 0x10000+0x2e8: partition table", self._status(self.run_verify(bytes(p))))
