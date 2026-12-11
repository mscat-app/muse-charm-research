"""Step G4R (romread): ROM-only stub read. Guard, flags/refusals, and end-to-end runs against the emulated boot ROM
(../romstub/emu_romstub.py: the ROM's real run-command parser and ADFU loop plus the stub, fake card_read).
No USB device and no serial port is ever opened: UsbTransport is either refused before pyusb is imported or
replaced by a sentinel."""
import argparse
import hashlib
import importlib.util
import os
import stat
import struct
import sys
import unittest
import zlib
from unittest import mock

from .helpers import TempDirCase
from .. import cli
from .. import constants as C
from .. import romread as R
from .. import safety
from .. import transport as T
from .. import wire as W
from ..transport import Transport, TransportTimeout

ROMSTUB = R.romstub_dir()
STUB_PATH = R.default_stub_path()


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


LAYOUT = _load("adfu_ro_test_romstub_layout", os.path.join(ROMSTUB, "layout.py"))
try:
    if ROMSTUB not in sys.path:
        sys.path.insert(0, ROMSTUB)
    E = _load("adfu_ro_test_emu_romstub", os.path.join(ROMSTUB, "emu_romstub.py"))
    BROM = os.environ.get("ROMSTUB_BROM", str(E.default_brom()))
    HAVE_EMU = os.path.isfile(BROM)
except ImportError:                    # pragma: no cover (unicorn missing)
    E, BROM, HAVE_EMU = None, None, False
HAVE_STUB = os.path.isfile(STUB_PATH)
G4R_SECTORS = (C.G4_START // 512, (C.G4_START + C.G4_LENGTH) // 512)


def _wr(path, data):
    with open(path, "wb") as f:
        f.write(data)


def _rd(path):
    with open(path, "rb") as f:
        return f.read()


STUB = _rd(STUB_PATH) if HAVE_STUB else b"\x70\x47" * 300


def policy(sectors=G4R_SECTORS, stub=STUB):
    return W.RomStubPolicy(stub, sectors)


def params(op, lba=0, count=0, chunk=0, seq=1, magic=C.ROMSTUB_MAGIC, out=None):
    w = [magic, op, lba, count, chunk, seq, C.ROMSTUB_STATUS_RUNNING] + [0] * 11
    if out:
        for i, v in out.items():
            w[i] = v
    return struct.pack("<18I", *w)


def write_cbw(addr, n, tag=5):
    return W.encode_rom("ram_write", tag, addr, n, profile="romstub")


# ---------------------------------------------------------------------------------------------- constants
class ConstantsTest(unittest.TestCase):
    def test_constants_mirror_romstub_layout(self):
        L = LAYOUT
        self.assertEqual(C.ROMSTUB_BASE, L.RS_CODE_BASE)
        self.assertEqual(C.ROMSTUB_CODE_MAX, L.RS_CODE_MAX)
        self.assertEqual(C.ROMSTUB_ENTRY, L.RS_ENTRY)
        self.assertEqual(C.ROMSTUB_PARAM, L.RS_PARAM)
        self.assertEqual(C.ROMSTUB_PARAM_SIZE, L.RS_PARAM_SIZE)
        self.assertEqual(C.ROMSTUB_BUF, L.RS_BUF)
        self.assertEqual(C.ROMSTUB_BUF_SIZE, L.RS_BUF_SIZE)
        self.assertEqual(C.ROMSTUB_MAGIC, L.RS_MAGIC)
        self.assertEqual((C.ROMSTUB_OP_READ, C.ROMSTUB_OP_RESET, C.ROMSTUB_OP_PING),
                         (L.RS_OP_READ, L.RS_OP_RESET, L.RS_OP_PING))
        self.assertEqual(C.ROMSTUB_MAX_SECTORS, L.RS_MAX_SECTORS)
        self.assertEqual(C.ROMSTUB_STATUS_RUNNING, L.RS_ST_RUNNING)
        self.assertEqual(C.ROMSTUB_WRITE_WINDOW, (0x2FF72000, 0x2FF72848))
        self.assertEqual(C.ROMSTUB_READ_WINDOWS, ((0x2FF72000, 0x2FF72848), (0x2FF73000, 0x2FF7D000)))
        self.assertEqual(params(1, 0x80, 64, 16, 7), L.pack_request(1, 0x80, 64, 16, 7))
        self.assertEqual(safety.G4R_SCOPE, (0x10000, 0x18000))

    @unittest.skipUnless(HAVE_STUB, "romstub/build/romstub.bin not built")
    def test_pinned_sha_is_the_current_build(self):
        self.assertEqual(hashlib.sha256(STUB).hexdigest(), C.ROMSTUB_SHA256,
                         "rebuild romstub (build.sh) and re-run its emulation before moving the pin")


# ---------------------------------------------------------------------------------------------- guard
class GuardTest(unittest.TestCase):
    def guard(self, sectors=G4R_SECTORS):
        return W.OutboundGuard("rom", allow_storage=False, profile="romstub", romstub_policy=policy(sectors))

    def test_constructor_binds_profile_and_policy(self):
        with self.assertRaises(ValueError):
            W.OutboundGuard("rom", allow_storage=False, profile="romstub")
        with self.assertRaises(ValueError):
            W.OutboundGuard("rom", romstub_policy=policy())
        with self.assertRaises(ValueError):
            W.OutboundGuard("loader", allow_storage=False, profile="romstub", romstub_policy=policy())
        with self.assertRaises(ValueError):
            W.OutboundGuard("rom", allow_storage=True, profile="romstub", romstub_policy=policy())
        with self.assertRaises(W.ForbiddenOpcode):
            W.encode_rom("inquiry", 1, profile="other")

    def test_whole_good_session_passes_and_stays_in_rom_stage(self):
        g = self.guard()
        g.check(W.encode_rom("inquiry", 1))
        g.check(write_cbw(C.ROMSTUB_BASE, len(STUB)))
        g.check(STUB)
        g.check(W.encode_rom("ram_read", 3, C.ROMSTUB_BASE, len(STUB), profile="romstub"))
        for op, lba, count, chunk in ((3, 0, 0, 0), (1, 0x80, 64, 0), (1, 0x80, 64, 16), (1, 0xBF, 1, 1),
                                      (2, 0, 0, 0)):
            g.check(write_cbw(C.ROMSTUB_PARAM, C.ROMSTUB_PARAM_SIZE))
            g.check(params(op, lba, count, chunk))
            g.check(W.encode_rom("run", 4, C.ROMSTUB_ENTRY, profile="romstub"))
            self.assertEqual(g.stage, "rom")
            g.check(W.encode_rom("ram_read", 5, C.ROMSTUB_PARAM, C.ROMSTUB_PARAM_SIZE, profile="romstub"))
            for off in range(0, 64 * 512, C.ROM_CHUNK):
                g.check(W.encode_rom("ram_read", 6, C.ROMSTUB_BUF + off, C.ROM_CHUNK, profile="romstub"))

    def test_ram_write_outside_stub_window_refused(self):
        g = self.guard()
        for addr, n in ((0x2FF70000, 0x100), (0x2FF71FFC, 8), (0x2FF72844, 8), (0x2FF73000, 0x200),
                        (0x2FF60AB0, 4), (0x0, 4), (0x2FF7E000, 4), (0x4000C020, 4)):
            raw = struct.pack("<II", n, addr)
            cbw = b"USBC" + struct.pack("<IIBBB", 9, n, 0, 0, 16) + bytes([0xCD, 0x13, 0, 0, 0]) + raw + bytes(3)
            with self.assertRaises(W.ForbiddenOpcode, msg=hex(addr)):
                g.check(cbw)

    def test_ram_read_outside_stub_windows_refused(self):
        g = self.guard()
        for addr, n in ((0x2FF70000, 0x100), (0x2FF72848, 4), (0x2FF72FFC, 8), (0x2FF7D000, 4), (0x194, 4),
                        (0x2FF60000, 0x100), (0x2FF7CFFC, 8)):
            raw = struct.pack("<II", n, addr)
            cbw = b"USBC" + struct.pack("<IIBBB", 9, n, 0x80, 0, 16) + bytes([0xCD, 0x93, 0, 0, 0]) + raw + bytes(3)
            with self.assertRaises(W.ForbiddenOpcode, msg=hex(addr)):
                g.check(cbw)

    def test_run_only_at_stub_entry(self):
        for entry in (C.LOADER_ENTRY, C.ROMSTUB_BASE, C.ROMSTUB_ENTRY + 2, C.ROMSTUB_PARAM | 1, 0x2FF73001, 0x221):
            cb = bytearray(16)
            cb[0], cb[1] = 0xCD, 0x20
            struct.pack_into("<I", cb, 9, entry)
            cbw = b"USBC" + struct.pack("<IIBBB", 9, 0, 0, 0, 16) + bytes(cb)
            with self.assertRaises(W.ForbiddenOpcode, msg=hex(entry)):
                self.guard().check(cbw)

    def test_loader_profile_still_refuses_stub_entry(self):
        with self.assertRaises(W.BadArgument):
            W.encode_rom("run", 1, C.ROMSTUB_ENTRY)
        g = W.OutboundGuard("rom")
        cbw = W.encode_rom("run", 1, C.ROMSTUB_ENTRY, profile="romstub")
        with self.assertRaises(W.ForbiddenOpcode):
            g.check(cbw)

    def test_other_rom_opcodes_and_loader_packets_refused(self):
        g = self.guard()
        g.check(W.encode_rom("run", 4, C.ROMSTUB_ENTRY, profile="romstub"))
        for pkt in (W.CONNECT_REQUEST, W.frame_ack(0), W.encode_loader(b"af", sub=1),
                    W.encode_loader(b"is", sub=1), W.encode_loader(b"rs", length=0x200, address=0x10000),
                    b"\x00" * 31, b"AT", b""):
            with self.assertRaises(W.ForbiddenOpcode):
                g.check(pkt)
        for op in range(256):
            for sub in (0x00, 0x10, 0x11, 0x12, 0x14, 0x21, 0x80, 0x90):
                cb = bytes([op, sub]) + bytes(14)
                cbw = b"USBC" + struct.pack("<IIBBB", 9, 0, 0, 0, 16) + cb
                if op == 0xCC:
                    continue                                   # inquiry: checked by exact re-encoding
                with self.assertRaises(W.ForbiddenOpcode):
                    g.check(cbw)

    def test_stub_code_payload_must_be_the_pinned_image(self):
        g = self.guard()
        g.check(write_cbw(C.ROMSTUB_BASE, len(STUB)))
        bad = bytearray(STUB)
        bad[10] ^= 1
        with self.assertRaises(W.ForbiddenOpcode):
            g.check(bytes(bad))
        g = self.guard()
        g.check(write_cbw(C.ROMSTUB_BASE + 0x400, 0x100))   # inside the window, beyond the image
        with self.assertRaises(W.ForbiddenOpcode):
            g.check(bytes(0x100))
        g = self.guard()
        g.check(write_cbw(C.ROMSTUB_BASE, len(STUB)))
        with self.assertRaises(W.ForbiddenOpcode):
            g.check(STUB[:-1])                               # wrong data-phase length

    def test_param_block_payload_rules(self):
        bad = (params(4), params(0), params(5), params(1, 0x7F, 2), params(1, 0xBF, 2), params(1, 0x80, 0),
               params(1, 0x80, 81), params(1, 0x80, 4, 8), params(1, 0, 1), params(1, 0xFFFFFFFF, 2),
               params(3, lba=0x80), params(2, count=1), params(3, magic=0x12345678),
               params(1, 0x80, 1, out={6: 0}), params(1, 0x80, 1, out={7: 1}), params(1, 0x80, 1, out={17: 1}))
        for blob in bad:
            g = self.guard()
            g.check(write_cbw(C.ROMSTUB_PARAM, C.ROMSTUB_PARAM_SIZE))
            with self.assertRaises(W.ForbiddenOpcode, msg=blob[:24].hex()):
                g.check(blob)
        g = self.guard()
        g.check(write_cbw(C.ROMSTUB_PARAM, 0x18))
        with self.assertRaises(W.ForbiddenOpcode):
            g.check(params(3)[:0x18])                          # partial parameter block
        g = self.guard()
        g.check(write_cbw(C.ROMSTUB_PARAM + 4, 4))
        with self.assertRaises(W.ForbiddenOpcode):
            g.check(struct.pack("<I", 1))                      # single field poke

    def test_policy_sector_range_is_the_requested_subrange(self):
        g = self.guard(sectors=(0x80, 0x88))
        g.check(write_cbw(C.ROMSTUB_PARAM, C.ROMSTUB_PARAM_SIZE))
        g.check(params(1, 0x80, 8))
        g.check(write_cbw(C.ROMSTUB_PARAM, C.ROMSTUB_PARAM_SIZE))
        with self.assertRaises(W.ForbiddenOpcode):
            g.check(params(1, 0x80, 9))

    def test_usb_transport_refuses_mismatched_step_and_profile_before_pyusb(self):
        with mock.patch.dict(sys.modules, {"usb": None, "usb.core": None, "usb.util": None}):
            with self.assertRaises(PermissionError):
                T.UsbTransport(T._make_approval("G4R"))                          # no policy
            with self.assertRaises(PermissionError):
                T.UsbTransport(T._make_approval("G4"), romstub_policy=policy())  # policy on another step
            with self.assertRaises(PermissionError):
                T.UsbTransport(T._make_approval("G3"), romstub_policy=policy())
            with self.assertRaises(PermissionError):
                T.UsbTransport(T._make_approval("G4R"), guard_stage="loader", romstub_policy=policy())
        with self.assertRaises(PermissionError):
            T.RealDeviceApproval("G4R", object())


# ---------------------------------------------------------------------------------------------- flags
class FlagsTest(TempDirCase):
    def argv(self, *extra, out=None):
        return ["romread", "--out", out or self.path("g4r.bin"), "--stub", STUB_PATH] + list(extra)

    def no_usb(self):
        return mock.patch.object(T, "UsbTransport", side_effect=AssertionError("UsbTransport must not be built"))

    def test_refusals_never_build_a_transport(self):
        exist = self.path("exists.bin")
        _wr(exist, b"")
        cases = [
            self.argv(),                                                           # no --real
            self.argv("--real"),                                                   # no approval flag
            self.argv("--i-have-user-approval-for-G4R"),                           # flag without --real
            self.argv("--real", "--i-have-user-approval-for-G4R", "--start", "0x0"),
            self.argv("--real", "--i-have-user-approval-for-G4R", "--start", "0x18000"),
            self.argv("--real", "--i-have-user-approval-for-G4R", "--length", "0x8200"),
            self.argv("--real", "--i-have-user-approval-for-G4R", "--start", "0x10100", "--length", "0x200"),
            self.argv("--real", "--i-have-user-approval-for-G4R", "--length", "0x0"),
            self.argv("--real", "--i-have-user-approval-for-G4R", "--retries", "9"),
            self.argv("--real", "--i-have-user-approval-for-G4R", out=exist),     # no overwrite
            self.argv("--real", "--i-have-user-approval-for-G4R", out="/dev/null"),
        ]
        with self.no_usb():
            for argv in cases:
                rc, out = self.run_cli(argv)
                self.assertEqual(rc, cli.EXIT_REFUSED, "%s\n%s" % (argv, out))
                self.assertIn("REFUSED", out)
        self.assertFalse(os.path.exists(self.path("g4r.bin.partial")))

    def test_wrong_stub_refused(self):
        bad = self.path("stub.bin")
        _wr(bad, b"\x70\x47" * 10)
        with self.no_usb():
            rc, out = self.run_cli(["romread", "--out", self.path("o.bin"), "--stub", bad, "--real",
                                    "--i-have-user-approval-for-G4R"])
        self.assertEqual(rc, cli.EXIT_REFUSED, out)
        self.assertIn("sha256", out)

    @unittest.skipUnless(HAVE_STUB, "romstub/build/romstub.bin not built")
    def test_all_flags_reach_usb_with_g4r_approval_and_narrow_policy(self):
        seen = {}

        def fake_usb(approval, wait_s=0.0, log=print, guard_stage="rom", romstub_policy=None):
            seen.update(step=approval.step, policy=romstub_policy, wait=wait_s)
            raise T.TransportError("no device in ROM ADFU mode (10d6:10d6) found")   # nothing opened

        with mock.patch.object(T, "UsbTransport", side_effect=fake_usb):
            rc, out = self.run_cli(self.argv("--real", "--i-have-user-approval-for-G4R", "--wait", "3"))
        self.assertEqual(rc, cli.EXIT_REFUSED, out)
        self.assertEqual(seen["step"], "G4R")
        self.assertEqual(seen["policy"].sector_range, G4R_SECTORS)
        self.assertEqual(seen["policy"].stub, STUB)
        self.assertEqual(seen["wait"], 3.0)
        self.assertFalse(os.path.exists(self.path("g4r.bin.partial")))      # dropped: nothing was sent

    def test_test_transport_cannot_be_combined_with_real(self):
        args = argparse.Namespace(out=self.path("o.bin"), stub=STUB_PATH, start=C.G4_START, length=C.G4_LENGTH,
                                  retries=1, real=True, i_have_user_approval_for_G4R=False, wait=0.0,
                                  expect_acpt_crc=C.ACPT_EXPECTED_CRC, no_expect_acpt_crc=False, param_raw=None,
                                  stock_app=None, stock_mbrec=None)
        with self.assertRaises(safety.Refused):
            cli.cmd_romread(args, log=lambda m: None, transport=object())

    def test_run_session_requires_a_romstub_guard(self):
        class Plain(Transport):
            pass
        with self.assertRaises(PermissionError):
            R.run_session(Plain(), STUB, C.G4_START, C.G4_LENGTH, log=lambda m: None)


# ---------------------------------------------------------------------------------------------- emulated ROM
class EmuTransport(Transport):
    """adfu_ro Transport over the emulated boot ROM (FakeRomDevice: real ROM run parser + loop + stub)."""
    kind = "emu-rom"

    def __init__(self, dev, pol, hang_after_runs=None):
        Transport.__init__(self, "rom", allow_storage=False, profile="romstub", romstub_policy=pol)
        self.dev, self.sent, self.runs, self.hang_after_runs = dev, [], 0, hang_after_runs
        self.closed = False

    def _write(self, data, timeout_ms=5000):
        self.sent.append(bytes(data))
        if self.hang_after_runs is not None and self.runs >= self.hang_after_runs:
            raise TransportTimeout("bulk OUT timeout (stub stuck)")
        if len(data) == 31 and data[:4] == b"USBC" and data[16] == 0x20:
            self.runs += 1
            if self.hang_after_runs is not None and self.runs >= self.hang_after_runs:
                self.dev.out += b"USBS" + bytes(9)       # the ROM CSW comes before the stub runs
                return
        self.dev.write(data)

    def read(self, max_len, timeout_ms=5000):
        if not self.dev.out:
            raise TransportTimeout("bulk IN timeout")
        n = min(max_len, len(self.dev.out), 64 * 1024)
        r = bytes(self.dev.out[:n])
        del self.dev.out[:n]
        return r

    def wait_gone(self, timeout_s):
        return bool(self.dev.emu.reset_seen)

    def close(self):
        self.closed = True


def g4r_card():
    """Fake eMMC whose sectors 0x80.. hold param_raw-like bytes: a valid ACPT table at 0x10000."""
    from ..fakeimage import build_image
    card = E.FakeCard(sectors=0x200)
    img = build_image(size=0x40000)
    card.data[0x10000:0x18000] = img[0x10000:0x18000]
    return card, bytes(img[0x10000:0x10400])


@unittest.skipUnless(HAVE_EMU and HAVE_STUB, "unicorn / public brom.bin / romstub build missing")
class EmulatedRomTest(TempDirCase):
    def make(self, card=None, inquiry=None, hang_after_runs=None, sectors=G4R_SECTORS):
        emu = E.RomEmu(BROM, None, card=card or E.FakeCard(sectors=0x200))
        dev = E.FakeRomDevice(emu) if inquiry is None else E.FakeRomDevice(emu, inquiry=inquiry)
        return emu, EmuTransport(dev, policy(sectors), hang_after_runs=hang_after_runs)

    def args(self, out, param_raw=None, **kw):
        a = dict(out=out, stub=STUB_PATH, start=C.G4_START, length=C.G4_LENGTH, retries=2, real=False,
                 i_have_user_approval_for_G4R=False, wait=0.0, expect_acpt_crc=C.ACPT_EXPECTED_CRC,
                 no_expect_acpt_crc=True, param_raw=param_raw, stock_app=None, stock_mbrec=None)
        a.update(kw)
        return argparse.Namespace(**a)

    def test_end_to_end_double_read_verify_and_reset(self):
        card, param = g4r_card()
        pr = self.path("param_raw.bin")
        _wr(pr, param)
        emu, t = self.make(card)
        out = self.path("g4r.bin")
        log = []
        rc = cli.cmd_romread(self.args(out, param_raw=pr), log=log.append, transport=t, sleep=lambda s: None)
        text = "\n".join(map(str, log))
        self.assertEqual(rc, cli.EXIT_OK, text)
        data = _rd(out)
        self.assertEqual(data, bytes(card.data[0x10000:0x18000]))
        self.assertTrue(emu.reset_seen)
        self.assertTrue(t.closed)
        self.assertIn("PASS 0x10000+0x400 byte-identical to param_raw.bin", text)
        self.assertIn("PASS ACPT CRC", text)
        # mode 600 for the image and the manifest, no partial left
        import json
        for p in (out, out + ".manifest.json"):
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600, p)
        self.assertFalse(os.path.exists(out + ".partial"))
        man = json.loads(_rd(out + ".manifest.json"))
        self.assertTrue(man["session_ended_with_stub_reset"])
        self.assertTrue(man["param_raw_match"])
        self.assertEqual(man["stub"]["sha256"], C.ROMSTUB_SHA256)
        self.assertEqual(man["blocks"][0]["crc32"], "0x%08x" % zlib.crc32(data))
        self.assertEqual(man["status"], "COMPLETE")
        # exactly two READ runs of sectors 0x80..0xbf, each card_read with interrupts masked
        reads = [c for c in emu.card_calls]
        self.assertEqual(sorted({(c["lba"], c["count"]) for c in reads}),
                         [(0x80 + 16 * i, 16) for i in range(4)])
        self.assertEqual(len(reads), 8)
        self.assertTrue(all(c["primask"] == 1 for c in reads))
        # what went on the wire: only ROM CBWs in the stub windows; the last CBW is the run of the RESET
        cbws = [d for d in t.sent if len(d) == 31 and d[:4] == b"USBC"]
        self.assertEqual({(d[15], d[16]) for d in cbws} - {(0xCC, 0)}, {(0xCD, 0x13), (0xCD, 0x93), (0xCD, 0x20)})
        for d in cbws:
            n, addr = struct.unpack_from("<II", d, 20)
            if d[16] == 0x20:
                self.assertEqual(addr, C.ROMSTUB_ENTRY)
            elif d[16] == 0x13:
                self.assertTrue(0x2FF72000 <= addr and addr + n <= 0x2FF72848, hex(addr))
            elif d[16] == 0x93:
                self.assertTrue(any(lo <= addr and addr + n <= hi for lo, hi in C.ROMSTUB_READ_WINDOWS), hex(addr))
        self.assertEqual(cbws[-1][16], 0x20)
        self.assertEqual(struct.unpack_from("<I", t.sent[-2], 4)[0], C.ROMSTUB_OP_RESET)
        stub_mmio = [(a, v) for s, a, _, v in emu.mmio_writes if s]
        self.assertTrue(all(a == E.L.WD_CTL and v in (0x1D, 0x5F) for a, v in stub_mmio))

    def test_param_raw_mismatch_is_a_verify_failure_but_session_ends(self):
        card, param = g4r_card()
        pr = self.path("param_raw.bin")
        bad = bytearray(param)
        bad[0x100] ^= 0xFF
        _wr(pr, bytes(bad))
        emu, t = self.make(card)
        log = []
        rc = cli.cmd_romread(self.args(self.path("o.bin"), param_raw=pr), log=log.append, transport=t,
                             sleep=lambda s: None)
        self.assertEqual(rc, cli.EXIT_VERIFY_FAILED, "\n".join(map(str, log)))
        self.assertTrue(emu.reset_seen)

    def test_wrong_rom_inquiry_writes_nothing(self):
        emu, t = self.make(inquiry=b"MOCKADFU-11")
        log = []
        rc = cli.cmd_romread(self.args(self.path("o.bin")), log=log.append, transport=t, sleep=lambda s: None)
        text = "\n".join(map(str, log))
        self.assertEqual(rc, cli.EXIT_SESSION_NOT_ENDED, text)
        self.assertEqual(len(t.sent), 1)                       # the inquiry CBW only
        self.assertIn("Do NOT unplug", text)
        self.assertIn("nothing was written", text)
        self.assertFalse(os.path.exists(self.path("o.bin")))

    def test_ping_mismatch_refuses_read_but_still_resets(self):
        emu, t = self.make()
        emu.w32(0x194, 0x1A93)                                 # "different ROM": API slot moved
        log = []
        rc = cli.cmd_romread(self.args(self.path("o.bin")), log=log.append, transport=t, sleep=lambda s: None)
        text = "\n".join(map(str, log))
        self.assertEqual(rc, cli.EXIT_DUMP_FAILED, text)
        self.assertIn("READ refused", text)
        self.assertFalse(emu.card_calls)
        self.assertTrue(emu.reset_seen)

    def test_card_error_reported_and_session_ends(self):
        emu, t = self.make(E.FakeCard(sectors=0x200, fail_lba=0x95))
        log = []
        rc = cli.cmd_romread(self.args(self.path("o.bin")), log=log.append, transport=t, sleep=lambda s: None)
        text = "\n".join(map(str, log))
        self.assertEqual(rc, cli.EXIT_DUMP_FAILED, text)
        self.assertIn("status 3, fail_lba 0x90", text)
        self.assertTrue(emu.reset_seen)
        self.assertFalse(os.path.exists(self.path("o.bin")))

    def test_silent_card_caught_by_poison(self):
        emu, t = self.make(E.FakeCard(sectors=0x200, silent_lba=0xA3))
        log = []
        rc = cli.cmd_romread(self.args(self.path("o.bin")), log=log.append, transport=t, sleep=lambda s: None)
        self.assertEqual(rc, cli.EXIT_DUMP_FAILED, "\n".join(map(str, log)))
        self.assertIn("not written by card_read", "\n".join(map(str, log)))
        self.assertTrue(emu.reset_seen)

    def test_stub_stuck_prints_guidance(self):
        emu, t = self.make(hang_after_runs=2)                  # PING ok, the first READ never answers
        log = []
        rc = cli.cmd_romread(self.args(self.path("o.bin")), log=log.append, transport=t, sleep=lambda s: None)
        text = "\n".join(map(str, log))
        self.assertEqual(rc, cli.EXIT_SESSION_NOT_ENDED, text)
        self.assertIn("RESET could not be sent", text)
        self.assertIn("Do NOT unplug", text)
        self.assertIn("battery drain", text)

    def test_subrange_and_policy(self):
        card, _ = g4r_card()
        emu, t = self.make(card, sectors=(0x80, 0x88))
        out = self.path("o.bin")
        rc = cli.cmd_romread(self.args(out, length=0x1000), log=lambda m: None, transport=t, sleep=lambda s: None)
        self.assertEqual(rc, cli.EXIT_OK)
        self.assertEqual(_rd(out), bytes(card.data[0x10000:0x11000]))

    def test_policy_mismatch_with_request_refused(self):
        emu, t = self.make(sectors=(0x80, 0x88))
        with self.assertRaises(PermissionError):
            R.run_session(t, STUB, C.G4_START, C.G4_LENGTH, log=lambda m: None)
        self.assertEqual(t.sent, [])


if __name__ == "__main__":
    unittest.main()
