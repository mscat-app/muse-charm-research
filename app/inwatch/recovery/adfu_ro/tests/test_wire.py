import struct
import unittest

from .. import constants as C
from .. import formats as F
from .. import wire as W

# Opcodes the encoder must refuse. These literals exist ONLY in tests (the package source scan forbids them).
FORBIDDEN_LOADER = ["ws", "es", "wm", "cf", "sf", "rx", "rr", "ic", "si", "gf", "ri", "rm", "rc",
                    "WS", "ES", "xx", "", "w", "wsx", "flash", "swrite", "clear_history", "erase", "serase"]


class TestLoaderEncoder(unittest.TestCase):
    def test_whitelist_is_frozen_and_minimal(self):
        self.assertIsInstance(W.LOADER_OPS, frozenset)
        self.assertEqual(W.LOADER_OPS, frozenset({b"is", b"rs", b"af"}))
        self.assertIsInstance(W.ROM_OPS, frozenset)
        self.assertEqual(W.ROM_OPS, frozenset({"inquiry", "ram_write", "ram_read", "run"}))
        with self.assertRaises(AttributeError):
            W.LOADER_OPS.add(b"ws")

    def test_forbidden_opcodes_rejected_before_building(self):
        for op in FORBIDDEN_LOADER:
            for form in (op, op.encode()):
                with self.assertRaises(W.ForbiddenOpcode, msg=repr(form)):
                    W.encode_loader(form, sub=0, length=0x200, address=0)
        for bad in (None, 0x7377, ["w", "s"], bytearray(b"es"), b"\x77\x73", b"\x65\x73"):
            with self.assertRaises(W.ForbiddenOpcode, msg=repr(bad)):
                W.encode_loader(bad, length=0x200)

    def test_is_only_sub1(self):
        pkt = W.encode_loader(b"is", sub=1)
        self.assertEqual(pkt, b"is" + struct.pack("<HIII", 1, 0, 0, 0))
        for sub in (0, 2, 3, 4, 5, 0x101):
            with self.assertRaises(W.BadArgument):
                W.encode_loader(b"is", sub=sub)
        with self.assertRaises(W.BadArgument):
            W.encode_loader(b"is", sub=1, length=0x200)

    def test_af_only_sub1_t0(self):
        self.assertEqual(W.encode_loader("af", sub=1), b"af" + struct.pack("<HIII", 1, 0, 0, 0))
        for sub in (0, 2, 3):
            with self.assertRaises(W.BadArgument):
                W.encode_loader(b"af", sub=sub)
        with self.assertRaises(W.BadArgument):
            W.encode_loader(b"af", sub=1, address=100)

    def test_rs_layout_and_limits(self):
        pkt = W.encode_loader(b"rs", length=0x4000, address=0x10000)
        self.assertEqual(len(pkt), 16)
        self.assertEqual(W.decode_loader(pkt), (b"rs", 0, 0x4000, 0x10000, 0))
        for length, addr in ((0, 0), (0x4200, 0), (0x100, 0), (0x200, 0x100), (0x200, -512),
                             (0x200, 0xFFFFFE00 + 0x200)):
            with self.assertRaises(W.BadArgument, msg=(length, addr)):
                W.encode_loader(b"rs", length=length, address=addr)
        with self.assertRaises(W.BadArgument):
            W.encode_loader(b"rs", sub=1, length=0x200)
        with self.assertRaises(W.BadArgument):
            W.encode_loader(b"rs", length=True)


class TestRomEncoder(unittest.TestCase):
    def test_rom_ops(self):
        cbw = W.encode_rom("inquiry", 2)
        self.assertEqual(len(cbw), 31)
        self.assertEqual(cbw[:4], b"USBC")
        self.assertEqual(cbw[15], 0xCC)
        run = W.encode_rom("run", 3, C.LOADER_ENTRY)
        self.assertEqual(run[15:17], b"\xcd\x20")
        self.assertEqual(struct.unpack_from("<I", run, 24)[0], C.LOADER_ENTRY)
        wr = W.encode_rom("ram_write", 4, C.LOADER_LOAD_ADDR, 4096)
        self.assertEqual(wr[15:17], b"\xcd\x13")
        self.assertEqual(struct.unpack_from("<II", wr, 20), (4096, C.LOADER_LOAD_ADDR))

    def test_rom_restrictions(self):
        for op in ("write", "erase", "flash", "switch", "cb", ""):
            with self.assertRaises(W.ForbiddenOpcode):
                W.encode_rom(op, 1)
        with self.assertRaises(W.BadArgument):
            W.encode_rom("run", 1, 0x2FF60001)
        for addr, n in ((0x2FF6F000, 0x100), (0x2FF80000, 0x10), (C.LOADER_LOAD_ADDR, 4097),
                        (C.LOADER_LOAD_ADDR + 0xFF00, 0x200), (0x40000000, 4), (C.LOADER_LOAD_ADDR, 0)):
            for op in ("ram_write", "ram_read"):
                with self.assertRaises(W.BadArgument, msg=(op, hex(addr), n)):
                    W.encode_rom(op, 1, addr, n)


class TestChecksums(unittest.TestCase):
    def test_crc8_maxim_matches_sdk_nibble_table(self):
        # nibble table from SDK nvram_config.c (standard CRC-8/MAXIM)
        t = [0x00, 0x5E, 0xBC, 0xE2, 0x61, 0x3F, 0xDD, 0x83, 0xC2, 0x9C, 0x7E, 0x20, 0xA3, 0xFD, 0x1F, 0x41,
             0x00, 0x9D, 0x23, 0xBE, 0x46, 0xDB, 0x65, 0xF8, 0x8C, 0x11, 0xAF, 0x32, 0xCA, 0x57, 0xE9, 0x74]

        def sdk(data, crc=0):
            for b in data:
                crc ^= b
                crc = t[crc & 0x0F] ^ t[16 + ((crc >> 4) & 0x0F)]
            return crc
        for data in (b"", b"\x01", b"123456789", bytes(range(256))):
            self.assertEqual(F.crc8_maxim(data), sdk(data))
        self.assertEqual(F.crc8_maxim(b"123456789"), 0xA1)       # CRC-8/MAXIM check value

    def test_crc16_xmodem_and_header(self):
        self.assertEqual(W.crc16(b"123456789"), 0x31C3)            # CRC-16/XMODEM check value
        h = W.frame_header(1, 0, 3, 14, ord("r"))
        self.assertEqual(W.parse_frame_header(h), (1, 0, 3, 14, ord("r")))
        with self.assertRaises(IOError):
            W.parse_frame_header(h[:5] + bytes([h[5] ^ 1]))


if __name__ == "__main__":
    unittest.main()
