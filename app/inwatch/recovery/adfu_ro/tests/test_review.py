"""Regression tests for the adversarial review fixes:

* outbound guard: nothing outside the whitelist reaches any transport, whatever bytes a caller passes;
* read scope: every rs (target, decoy, probe) stays inside the approved step's window (G4 strict);
* unwitnessed sectors are recorded, never silently accepted; a block with no witnessed sector aborts;
* lost run CSW / failed handshake still end with the handshake + 'af' sub=1;
* late USB data after a resync cannot shift later reads into accepted data;
* output paths inside the source tree are refused; argument errors surface before any device traffic.
"""
import json
import os
import random
import struct
import unittest
from unittest import mock

from .. import cli
from .. import constants as C
from .. import safety
from .. import session as S
from .. import transport as T
from .. import wire as W
from ..dumper import DumpError, Dumper
from ..fakeimage import build_fake_loader, build_image
from ..mock import MockDevice, MockTransport
from .helpers import TempDirCase, device, run_mock_session


def _loader_stage_transport(dev=None):
    dev = dev or device()
    dev.state = "loader"
    dev.driver = "card"
    return dev, MockTransport(dev, guard_stage="loader")


class TestOutboundGuard(unittest.TestCase):
    FORBIDDEN = [b"ws", b"es", b"wm", b"cf", b"sf", b"rx", b"rr", b"ic", b"si", b"gf", b"ri", b"rm", b"rc",
                 b"WS", b"\x00\x00", b"aa"]

    def test_raw_forbidden_loader_bytes_never_reach_the_device(self):
        dev, t = _loader_stage_transport()
        for op in self.FORBIDDEN:
            for sub, ln, addr in ((0, 0x200, 0), (1, 0x4000, 0xD2000), (0, 0, 0)):
                pkt = op + struct.pack("<HIII", sub, ln, addr, 0)
                with self.assertRaises(W.ForbiddenOpcode, msg=pkt):
                    t.write(pkt)
        bad_args = [b"is" + struct.pack("<HIII", 0, 0, 0, 0),          # SPI NOR
                    b"is" + struct.pack("<HIII", 5, 0, 0, 0),          # NULL driver
                    b"af" + struct.pack("<HIII", 0, 0, 0, 0),          # hang
                    b"af" + struct.pack("<HIII", 2, 0, 0, 0),          # power off
                    b"af" + struct.pack("<HIII", 1, 0, 100, 0),        # t != 0
                    b"rs" + struct.pack("<HIII", 0, 0x4200, 0, 0),     # > one driver read
                    b"rs" + struct.pack("<HIII", 0, 0x200, 0x100, 0),  # unaligned
                    b"rs" + struct.pack("<HIII", 0, 0x200, 0, 1)]      # trailing word not zero
        for pkt in bad_args:
            with self.assertRaises(W.ForbiddenOpcode, msg=pkt):
                t.write(pkt)
        for blob in (b"", b"x", b"rs", bytes(17), bytes(31), b"USBC" + bytes(27), W.frame_ack(1),
                     W.frame_header(1, 0, 0, 0, ord("R")), W.frame_header(1, 0, 0, 0, ord("d"))):
            with self.assertRaises(W.ForbiddenOpcode, msg=blob):
                t.write(blob)
        self.assertEqual(dev.log, [])                                  # the device saw nothing at all

    def test_random_16_byte_writes(self):
        dev, t = _loader_stage_transport()
        rnd = random.Random(5)
        allowed = 0
        for _ in range(20000):
            op = rnd.choice([b"is", b"rs", b"af", b"ws", b"es"]) if rnd.random() < 0.5 else rnd.randbytes(2)
            pkt = op + rnd.randbytes(14)
            try:
                t.guard.check(pkt)
            except W.ForbiddenOpcode:
                continue
            allowed += 1
            self.assertIn(pkt[:2], (b"is", b"rs", b"af"))
            self.assertEqual(W.encode_loader(*W.decode_loader(pkt)[:4]), pkt)
        self.assertEqual(allowed, 0)          # random tails never form a valid whitelisted command

    def test_rom_stage_guard(self):
        dev = device()
        t = MockTransport(dev)
        cb = bytearray(16)
        cb[0], cb[1] = 0xCD, 0x10                                       # unknown ROM sub-opcode
        for bad in (W._cbw(2, 0, False, cb),
                    W._cbw(2, 0x10, False, bytes([0xCD, 0x13, 0, 0, 0]) + struct.pack("<II", 0x10, 0x2FF60000)),
                    W._cbw(2, 0, False, bytes([0xCD, 0x20, 0, 0, 0, 0, 0, 0, 0]) + struct.pack("<I", 0x2FF60001)),
                    b"ws" + bytes(14), W.CONNECT_REQUEST):
            with self.assertRaises(W.ForbiddenOpcode, msg=bytes(bad).hex()):
                t.write(bad)
        # ram_write CBW must be followed by exactly the announced data length
        t.write(W.encode_rom("ram_write", 3, C.LOADER_LOAD_ADDR, 0x100))
        with self.assertRaises(W.ForbiddenOpcode):
            t.write(bytes(0x80))
        # no loader command before the run CBW, no ROM command after it
        with self.assertRaises(W.ForbiddenOpcode):
            t.write(W.encode_loader(b"rs", length=0x200))
        dev2 = device()
        t2 = MockTransport(dev2)
        rom = S.RomClient(t2, lambda m: None)
        S.start_loader(rom, build_fake_loader(), sleep=lambda s: None, log=lambda m: None)
        self.assertEqual(t2.guard.stage, "loader")
        with self.assertRaises(W.ForbiddenOpcode):
            t2.write(W.encode_rom("inquiry", 99))

    def test_transport_without_guard_refuses(self):
        class Naked(T.Transport):
            def __init__(self):
                pass                            # forgot to call Transport.__init__

            def _write(self, data, timeout_ms):
                raise AssertionError("must not be reached")
        with self.assertRaises(PermissionError):
            Naked().write(W.CONNECT_REQUEST)

    def test_int_subclass_rejected(self):
        class Liar(int):
            def __ne__(self, other):
                return False
        with self.assertRaises(W.BadArgument):
            W.encode_loader(b"is", sub=Liar(0))
        with self.assertRaises(W.BadArgument):
            W.encode_rom("run", 1, Liar(C.LOADER_ENTRY))


class TestReadScope(unittest.TestCase):
    def _rs_addresses(self, dev):
        return [(r["address"], r["length"]) for r in dev.log if r["stage"] == "loader" and r["op"] == "rs"]

    def test_g4_scope_strict_and_unwitnessed_recorded(self):
        img = build_image()
        dev = device(img)
        data, dumper, ended = run_mock_session(dev, C.G4_START, C.G4_LENGTH, decoy_scope="G4")
        self.assertTrue(ended)
        self.assertEqual(data, bytes(img[C.G4_START:C.G4_START + C.G4_LENGTH]))
        lo, hi = safety.G4_SCOPE
        for a, n in self._rs_addresses(dev):
            self.assertTrue(lo <= a and a + n <= hi, hex(a))
        self.assertTrue(dumper.unwitnessed)
        # the ACPT sectors (the G4 criterion) are witnessed
        self.assertNotIn(0x10000, dumper.unwitnessed)
        self.assertNotIn(0x10200, dumper.unwitnessed)

    def test_g4_scope_with_stale_reads(self):
        img = build_image()
        for seed in range(12):
            rnd = random.Random(seed)
            dev = device(img)
            for a in (0x10000, 0x14000):
                if rnd.random() < 0.7:
                    dev.fail_reads[a] = rnd.randint(1, 3)
            try:
                data, dumper, ended = run_mock_session(dev, C.G4_START, C.G4_LENGTH, decoy_scope="G4")
            except DumpError:
                self.assertEqual(dev.state, "reset")
                continue
            lo, hi = safety.G4_SCOPE
            for a, n in self._rs_addresses(dev):
                self.assertTrue(lo <= a and a + n <= hi)
            want = bytes(img[C.G4_START:C.G4_START + C.G4_LENGTH])
            for off in range(0, C.G4_LENGTH, C.SECTOR):
                if C.G4_START + off not in dumper.unwitnessed:
                    self.assertEqual(data[off:off + C.SECTOR], want[off:off + C.SECTOR], "seed %d" % seed)
            self.assertEqual(data[:0x400], want[:0x400], "seed %d: ACPT must be exact" % seed)

    def test_driver_always_failing_in_g4_scope_aborts(self):
        dev = device()
        dev.is_init_fails = True                    # 'is' fails -> the tool must not read at all
        with self.assertRaises(S.SessionError):
            run_mock_session(dev, C.G4_START, C.G4_LENGTH, decoy_scope="G4")
        self.assertEqual(self._rs_addresses(dev), [])
        dev = device()
        dev.driver = None

        class Always(dict):
            def get(self, k, d=None):
                return 1

            def __setitem__(self, k, v):
                pass
        dev.fail_reads = Always()
        with self.assertRaises(DumpError):
            run_mock_session(dev, C.G4_START, C.G4_LENGTH, decoy_scope="G4", max_retries=3)
        self.assertEqual(dev.state, "reset")

    def test_scope_must_contain_range(self):
        with self.assertRaises(ValueError):
            Dumper(None, 0, 0x480000, decoy_scope=safety.G4_SCOPE)
        with self.assertRaises(ValueError):
            Dumper(None, -0x200, 0x200)

    def test_cli_mock_uses_step_scope(self):
        self.assertEqual(safety.read_scope(None, 0x10000, 0x8000), safety.G4_SCOPE)
        self.assertEqual(safety.read_scope(None, 0, 0x480000), safety.G5_SCOPE)
        self.assertEqual(safety.read_scope(None, 0xD500000, 0x4000), (0xD500000, 0xD504000))
        appr = T._make_approval("G4")
        self.assertEqual(safety.read_scope(appr, 0x10000, 0x8000), safety.G4_SCOPE)


class _NoRunCsw(MockDevice):
    """The ROM starts the loader but its run CSW never reaches the host."""

    def _rom(self, data):
        r = super()._rom(data)
        if self.state == "handshake" and self.out and self.out[-1][:4] == b"USBS" and \
                self.log and self.log[-1]["op"] == "run":
            self.out.pop()
        return r


class _IgnoreFirstConnect(MockDevice):
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._ignored = False

    def _handshake(self, data):
        if not self._ignored and data == W.CONNECT_REQUEST:
            self._ignored = True
            self.log.append({"stage": "loader", "op": "connect-ignored"})
            return
        return super()._handshake(data)


class TestSessionEnd(TempDirCase):
    def _cli_with(self, dev_cls, out, extra=()):
        orig = cli._mock_transport

        def fake(args, log):
            dev = dev_cls(build_image())
            self.dev = dev
            return dev, MockTransport(dev)
        with mock.patch.object(cli, "_mock_transport", fake):
            return self.run_cli(self.mock_args(out, ["--start", "0x10000", "--length", "0x8000"] + list(extra)))

    def test_lost_run_csw_still_ends_session(self):
        rc, text = self._cli_with(_NoRunCsw, self.path("a.bin"))
        self.assertEqual(rc, cli.EXIT_DUMP_FAILED, text)
        ops = [r["op"] for r in self.dev.log if r["stage"] == "loader"]
        self.assertEqual(ops[-1], "af")
        self.assertIn("connect", ops)
        self.assertEqual(self.dev.state, "reset")
        self.assertIn("session ended", text)

    def test_failed_handshake_retried_before_af(self):
        rc, text = self._cli_with(_IgnoreFirstConnect, self.path("b.bin"))
        self.assertEqual(rc, cli.EXIT_DUMP_FAILED, text)
        ops = [r["op"] for r in self.dev.log if r["stage"] == "loader"]
        self.assertEqual(ops, ["connect-ignored", "connect", "af"])
        self.assertEqual(self.dev.state, "reset")

    def test_argument_errors_before_device_traffic(self):
        out = self.path("c.bin")
        for extra in (["--start=-0x200"], ["--start", "0xfffffe00", "--length", "0x400"], ["--max-retries=-1"]):
            rc, text = self.run_cli(self.mock_args(out, extra))
            self.assertEqual(rc, cli.EXIT_REFUSED, (extra, text))
            self.assertFalse(os.path.exists(out + ".partial"))


class _LateData(MockDevice):
    """After a partial transfer, the remainder is withheld while the host drains and only delivered later,
    in front of the next reply (models data that arrives after the host gave up)."""

    def __init__(self, *a, release_after=6, trigger=None, **k):
        super().__init__(*a, **k)
        self.trigger = trigger or set()
        self.release_after = release_after
        self.stash = None
        self.hold = 0
        self.late_events = 0

    def host_read(self, max_len):
        if self.hold:
            self.hold -= 1
            self.in_reads += 1
            if self.hold == 0 and self.stash:
                self.out.insert(0, self.stash)       # late remainder now precedes newer data
                self.stash = None
            raise T.TransportTimeout("mock: withheld")
        if self.in_reads + 1 in self.trigger and self.out and len(self.out[0]) > 1024:
            self.in_reads += 1
            head = self.out.pop(0)
            self.stash = head[512:]
            self.hold = self.release_after
            self.late_events += 1
            return head[:512]
        return super().host_read(max_len)


class TestLateDataResync(unittest.TestCase):
    def test_late_remainder_never_yields_wrong_data(self):
        img = build_image()
        results = {"exact": 0, "aborted": 0}
        for seed in range(10):
            rnd = random.Random(seed)
            trig = set(rnd.sample(range(30, 400), 3))
            for release in (1, 2, 3, 5, 8):
                dev = _LateData(img, trigger=trig, release_after=release)
                try:
                    data, dumper, ended = run_mock_session(dev, 0x0, 0x100000)
                except (DumpError, IOError, S.SessionError):
                    results["aborted"] += 1
                    continue
                self.assertEqual(data, bytes(img[:0x100000]), "seed %d release %d" % (seed, release))
                results["exact"] += 1
                results["late_events"] = results.get("late_events", 0) + dev.late_events
                results["probes"] = results.get("probes", 0) + dumper.stats["sync_probes"]
        self.assertGreater(results["exact"], 0, results)
        self.assertGreater(results["late_events"], 0, results)
        self.assertGreater(results["probes"], 0, results)


class TestOutputInSourceTree(TempDirCase):
    def test_refused_inside_package_tree(self):
        pkg = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for p in (os.path.join(pkg, "dump_should_never_exist.bin"),
                  os.path.join(os.path.dirname(pkg), "dump_should_never_exist.bin")):
            with self.assertRaises(safety.Refused, msg=p):
                safety.check_output_path(p)
            self.assertFalse(os.path.exists(p))
        d = os.path.join(self.tmp, "muse-charm-research")
        os.mkdir(d)
        with self.assertRaises(safety.Refused):
            safety.check_output_path(os.path.join(d, "x.bin"))


class TestWitnessInVerify(TempDirCase):
    def test_manifest_unwitnessed_non_uniform_fails(self):
        from .. import verify as V
        img = bytes(build_image()[:0x20000])
        rep = V.verify(img, unwitnessed=[0x10000])           # ACPT sector: non-uniform content
        self.assertTrue(rep.failed)
        self.assertIn("NOT witnessed", rep.text())
        rep = V.verify(img, unwitnessed=[0x14000])           # zero filler
        self.assertFalse(rep.failed)
        self.assertIn("WARN", rep.text())
        rep = V.verify(img, unwitnessed=[])
        self.assertIn("PASS every sector witnessed", rep.text())

    def test_cli_manifest_records_scope_and_witness(self):
        out = self.path("g4.bin")
        rc, text = self.run_cli(self.mock_args(out, ["--start", "0x10000", "--length", "0x8000"]))
        self.assertEqual(rc, 0, text)
        with open(out + ".manifest.json") as f:
            m = json.load(f)
        self.assertEqual(m["read_scope"], {"start": "0x10000", "end": "0x18000"})
        self.assertFalse(m["fully_witnessed"])
        for a in m["decoy_addresses"]:
            self.assertTrue(0x10000 <= int(a, 0) < 0x18000, a)
        rc2, text2 = self.run_cli(["verify", out, "--manifest", out + ".manifest.json"])
        self.assertIn("NOT witnessed", text2)


if __name__ == "__main__":
    unittest.main()
