#!/usr/bin/env python3
"""Offline tests for the ROM-only read stub. Nothing here touches a device.

Needs: clang (thumbv8m), the inwatch venv (unicorn, capstone, pyelftools) and the public leopard
brom.bin (path from $ROMSTUB_BROM or emu_romstub.default_brom()).

    ../../.venv/bin/python -I tests/test_romstub.py -v
"""
import os
import re
import shutil
import struct
import subprocess
import sys
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import layout as L  # noqa: E402
import host_session as H  # noqa: E402

try:
    import emu_romstub as E  # noqa: E402
    HAVE_UNICORN = True
except ImportError:              # pragma: no cover
    HAVE_UNICORN = False

BROM = Path(os.environ.get("ROMSTUB_BROM", str(E.default_brom() if HAVE_UNICORN else "")))
STUB = ROOT / "build" / "romstub.bin"


def build():
    subprocess.run(["zsh", str(ROOT / "build.sh")], check=True, capture_output=True, text=True)


class RecordingLink:
    """Wraps a Link and records every CBW the host sends."""

    def __init__(self, inner):
        self.inner, self.cbws, self.writes = inner, [], 0

    def write(self, data):
        self.writes += 1
        d = bytes(data)
        if len(d) == 31 and d[:4] == b"USBC":
            self.cbws.append(d)
        self.inner.write(d)

    def read(self, n, timeout_ms=5000):
        return self.inner.read(n, timeout_ms)


class CorruptingDevice(E.FakeRomDevice if HAVE_UNICORN else object):
    """Flips one bit in the first buffer read (models a bad USB copy)."""

    def __init__(self, emu):
        super().__init__(emu)
        self.done = False

    def write(self, data):
        before = len(self.out)
        super().write(data)
        d = bytes(data)
        if (not self.done and len(d) == 31 and d[16] == 0x93
                and struct.unpack_from("<I", d, 24)[0] == L.RS_BUF):
            self.out[before + 100] ^= 0x04
            self.done = True


class FlakyCard(E.FakeCard if HAVE_UNICORN else object):
    """Returns a different byte on every other read of one sector (models a marginal card)."""

    def __init__(self, bad_lba, **kw):
        super().__init__(**kw)
        self.bad_lba, self.n = bad_lba, 0

    def read(self, lba, count):
        d = super().read(lba, count)
        if d is not None and lba <= self.bad_lba < lba + count:
            self.n += 1
            if self.n % 2 == 0:
                b = bytearray(d)
                b[(self.bad_lba - lba) * 512 + 7] ^= 0xFF
                d = bytes(b)
        return d


class EarlyResultDevice(E.FakeRomDevice if HAVE_UNICORN else object):
    """The first result-block read after each run is answered BEFORE the stub ran (the race between the
    ROM's run CSW and its main loop launching the stub): it returns the block as the host wrote it."""

    def __init__(self, emu):
        super().__init__(emu)
        self.early = 0
        self.armed = False
        self.written = None

    def write(self, data):
        d = bytes(data)
        if self.pending_write is not None and self.pending_write[0] == L.RS_PARAM:
            self.written = d
        if len(d) == 31 and d[:4] == b"USBC" and d[16] == 0x20:
            self.armed = True
        elif (self.armed and len(d) == 31 and d[:4] == b"USBC" and d[16] == 0x93
              and struct.unpack_from("<I", d, 24)[0] == L.RS_PARAM):
            self.armed = False
            self.early += 1
            self.cbws.append(d)
            self.out += self.written + self._csw()
            return
        super().write(d)


class TestLayout(unittest.TestCase):
    def test_header_matches_python_mirror(self):
        defs, fields = L.parse_header()
        for name in ("RS_CODE_BASE", "RS_CODE_MAX", "RS_PARAM", "RS_BUF", "RS_BUF_SIZE", "RS_SECTOR",
                     "RS_DEFAULT_CHUNK", "BROM_API_CARD_READ", "BROM_ROM_END", "BROM_RUN_FLAG",
                     "BROM_LOOP_RET", "WD_CTL", "WD_CTL_FEED", "WD_CTL_RESET", "RS_MAGIC", "RS_VERSION", "RS_POISON",
                     "RS_OP_PING", "RS_OP_READ", "RS_OP_RESET", "RS_ST_OK", "RS_ST_BAD_MAGIC",
                     "RS_ST_BAD_ARGS", "RS_ST_CARD_ERR", "RS_ST_BAD_API", "RS_ST_BAD_OP",
                     "RS_ST_RUNNING", "RS_F_ROM_MATCH", "RS_F_FLAG_CLEAR", "RS_PARAM_SIZE"):
            self.assertEqual(defs[name], getattr(L, name), name)
        self.assertEqual([n for n, _ in fields], list(L.PARAM_FIELDS))
        self.assertEqual([o for _, o in fields], [4 * i for i in range(len(L.PARAM_FIELDS))])

    def test_window_is_above_mbrec_and_inside_loader_area(self):
        self.assertGreaterEqual(L.RS_CODE_BASE, 0x2FF71600)          # DT mbrec image ends below
        self.assertLessEqual(L.RS_BUF + L.RS_BUF_SIZE, 0x2FF7DF64)   # vendor loader extent
        self.assertLessEqual(L.RS_CODE_BASE + L.RS_CODE_MAX, L.RS_PARAM)
        self.assertLessEqual(L.RS_PARAM + L.RS_PARAM_SIZE, L.RS_BUF)


@unittest.skipUnless(shutil.which("clang"), "clang not available")
class TestBuild(unittest.TestCase):
    def test_build_reproducible_and_small(self):
        build()
        blob = STUB.read_bytes()
        self.assertLessEqual(len(blob), L.RS_CODE_MAX)
        lst = (ROOT / "build" / "romstub.lst").read_text()
        # the stub's only stores to MMIO-looking constants are WD_CTL; no SVC/BKPT
        self.assertNotIn("svc", lst)
        self.assertNotIn("bkpt", lst)


@unittest.skipUnless(HAVE_UNICORN and BROM.is_file() and shutil.which("clang"), "unicorn/brom.bin/clang missing")
class TestEmulation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        build()
        cls.stub = STUB.read_bytes()

    def test_selfcheck_all_pass(self):
        self.assertTrue(E.selfcheck(str(BROM), str(STUB)))

    def session(self, card=None, device_cls=None, record=True):
        emu = E.RomEmu(BROM, None, card=card)
        dev = (device_cls or E.FakeRomDevice)(emu)
        link = RecordingLink(dev) if record else dev
        return emu, link, H.RomStubReader(link, self.stub)

    def test_host_end_to_end_double_read(self):
        emu, link, r = self.session()
        r.upload()
        p = r.ping()
        self.assertTrue(r.rom_ok, p)
        data = r.read_range(0x80, 200)                   # 3 blocks (80, 80, 40), each read twice
        self.assertEqual(data, emu.card.read(0x80, 200))
        self.assertEqual(sum(1 for c in emu.card_calls), 2 * (5 + 5 + 3))
        self.assertTrue(all(c["primask"] == 1 for c in emu.card_calls))
        r.leave()
        self.assertTrue(emu.reset_seen)
        cbs = {(c[15], c[16]) for c in link.cbws}
        self.assertTrue(cbs <= H.ALLOWED_CB, cbs)
        for c in link.cbws:
            n, addr = struct.unpack_from("<II", c, 20)
            if c[16] == 0x20:
                self.assertEqual(addr, L.RS_ENTRY)
            else:
                self.assertTrue(L.RS_WINDOW[0] <= addr and addr + n <= L.RS_WINDOW[1], hex(addr))
        writes = [(a, v) for s, a, _, v in emu.mmio_writes if s]
        self.assertTrue(all(a == L.WD_CTL and v in (L.WD_CTL_FEED, L.WD_CTL_RESET) for a, v in writes))

    def test_read_refused_before_matching_ping(self):
        _, _, r = self.session()
        r.upload()
        with self.assertRaises(H.RomStubError):
            r.read_block(0, 1)

    def test_unknown_rom_shape_leaves_rom_ram_alone(self):
        emu, _, r = self.session()
        r.upload()
        # call the stub from somewhere else than the public ROM loop (LR != 0x19f3)
        emu.uc.mem_write(L.RS_PARAM, L.pack_request(L.RS_OP_PING, seq=42))
        emu.uc.mem_write(L.BROM_RUN_FLAG, b"\xff")
        from unicorn.arm_const import UC_ARM_REG_LR, UC_ARM_REG_SP, UC_ARM_REG_PC
        emu.uc.reg_write(UC_ARM_REG_SP, E.MBREC_SP)
        emu.uc.reg_write(UC_ARM_REG_LR, E.SENTINEL | 1)
        emu.uc.emu_start(L.RS_ENTRY, E.SENTINEL, count=100000)
        self.assertEqual(emu.uc.reg_read(UC_ARM_REG_PC), E.SENTINEL)
        p = L.unpack(bytes(emu.uc.mem_read(L.RS_PARAM, L.RS_PARAM_SIZE)))
        self.assertEqual((p["status"], p["done_seq"], p["flags"]), (L.RS_ST_OK, 42, 0))
        self.assertEqual(emu.r8(L.BROM_RUN_FLAG), 0xFF)              # untouched

    def test_usb_copy_corruption_detected(self):
        _, _, r = self.session(device_cls=CorruptingDevice)
        r.upload()
        r.ping()
        with self.assertRaisesRegex(H.RomStubError, "CRC"):
            r.read_block(0x10, 8)

    def test_card_error_reported(self):
        _, _, r = self.session(card=E.FakeCard(fail_lba=0x22))
        r.upload()
        r.ping()
        with self.assertRaisesRegex(H.RomStubError, "status 3, fail_lba 0x20"):
            r.read_block(0x20, 8, chunk=4)

    def test_result_read_answered_before_stub_ran_is_polled_again(self):
        emu, link, r = self.session(device_cls=EarlyResultDevice)
        r.sleep = lambda s: None
        r.upload()
        r.ping()
        self.assertTrue(r.rom_ok)
        data = r.read_range(0x80, 0x40)
        self.assertEqual(data, emu.card.read(0x80, 0x40))
        self.assertEqual(link.inner.early, 3)                 # ping + two reads
        self.assertEqual(sum(1 for e in r.log if e[0] == "poll"), 3)

    def test_silent_card_caught_by_poison(self):
        _, _, r = self.session(card=E.FakeCard(silent_lba=0x9a))
        r.upload()
        r.ping()
        with self.assertRaisesRegex(H.RomStubError, "not written by card_read"):
            r.read_range(0x80, 0x40)

    def test_flaky_card_caught_by_double_read(self):
        _, _, r = self.session(card=FlakyCard(bad_lba=0x41))
        r.upload()
        r.ping()
        with self.assertRaisesRegex(H.RomStubError, "differ"):
            r.read_range(0x40, 4, retries=1)

    def test_guards(self):
        _, _, r = self.session()
        with self.assertRaises(H.RomStubError):
            r.ops.write_ram(0x2FF60AB0, b"\0" * 4)      # ROM state block
        with self.assertRaises(H.RomStubError):
            r.ops.read_ram(0x0, 16)                      # ROM
        with self.assertRaises(H.RomStubError):
            r.ops.run(0x2FF70001)                        # loader entry, not ours
        with self.assertRaises(H.RomStubError):
            H.cbw(1, 0, False, bytes([0xCC]) + bytes(15))
        with self.assertRaises(H.RomStubError):
            r.read_block(0, 81)


class TestStaticSafety(unittest.TestCase):
    FILES = sorted(p for p in ROOT.rglob("*") if p.is_file() and p.suffix in (".py", ".c", ".h", ".sh", ".md")
                   and "build" not in p.parts)

    def test_no_device_access_or_personal_paths(self):
        bad = [r"/dev/(cu|tty)", r"\busb\.core\b", r"^\s*import\s+usb\b", r"^\s*import\s+serial\b",
               r"/Volumes", r"\bdiskutil\b", r"\bdd\s+if=", r"/Us" r"ers/", r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b",
               r"AT\+"]
        for p in self.FILES:
            if p.name == "test_romstub.py":
                continue
            text = p.read_text()
            for pat in bad:
                self.assertIsNone(re.search(pat, text, re.M), "%s matches %s" % (p.name, pat))

    def test_no_loader_storage_commands(self):
        pat = re.compile(r"""["'](ws|es|swrite|clear_history|flash|rs|is|af)["']""")
        for p in self.FILES:
            if p.suffix == ".py" and p.name != "test_romstub.py":
                self.assertIsNone(pat.search(p.read_text()), p.name)

    def test_cbw_builder_whitelist(self):
        self.assertEqual(H.ALLOWED_CB, {(0xCD, 0x13), (0xCD, 0x93), (0xCD, 0x20)})
        for op in range(256):
            for sub in (0x00, 0x10, 0x13, 0x20, 0x93):
                cb = bytes([op, sub]) + bytes(14)
                if (op, sub) in H.ALLOWED_CB:
                    H.cbw(1, 0, False, cb)
                else:
                    with self.assertRaises(H.RomStubError):
                        H.cbw(1, 0, False, cb)


if __name__ == "__main__":
    unittest.main()
