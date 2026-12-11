"""Error injection: stale buffer (whole and per sector), USB bit flip, short reads, USB timeouts, card init
failure, persistent failure. The session must always end with 'af' sub=1."""
import os
import unittest

from .. import constants as C
from .. import session as S
from ..dumper import DumpError, Dumper
from ..fakeimage import build_image
from ..mock import MockTransport
from .helpers import TempDirCase, device, run_mock_session


class TestStaleBuffer(unittest.TestCase):
    def test_single_stale_reads_detected(self):
        img = build_image()
        dev = device(img)
        for a in (0x0, 0x10000, 0xD4000, 0x3D0000, 0x47C000):
            dev.fail_reads[a] = 1
        data, dumper, ended = run_mock_session(dev, 0, C.DEFAULT_LENGTH)
        self.assertTrue(ended)
        self.assertEqual(data, bytes(img[:C.DEFAULT_LENGTH]))

    def test_consecutive_stale_reads_not_fooled(self):
        """Three failures in a row at one address: a naive 'read twice and compare' would accept the
        previous block's bytes; the witnessed algorithm must not."""
        img = build_image()
        dev = device(img)
        dev.fail_reads[0xD8000] = 3
        dev.fail_reads[0x100000] = 2
        data, dumper, ended = run_mock_session(dev, 0xD0000, 0x40000)
        self.assertEqual(data, bytes(img[0xD0000:0x110000]))
        self.assertGreater(dumper.stats["retries"], 0)
        self.assertTrue(ended)

    def test_naive_double_read_would_fail(self):
        """Sanity check of the fault model: two stale reads return identical wrong bytes."""
        img = build_image()
        dev = device(img)
        t = MockTransport(dev)
        rom, loader = S.RomClient(t, lambda m: None), S.LoaderClient(t, lambda m: None)
        from ..fakeimage import build_fake_loader
        S.start_loader(rom, build_fake_loader(), sleep=lambda s: None, log=lambda m: None)
        loader.connect()
        loader.storage_init_card()
        prev = loader.storage_read(0xD4000, 0x4000)
        dev.fail_reads[0xD8000] = 2
        r1 = loader.storage_read(0xD8000, 0x4000)
        r2 = loader.storage_read(0xD8000, 0x4000)
        self.assertEqual(r1, r2)                       # naive check passes ...
        self.assertEqual(r1, prev)                     # ... with the previous block's content
        self.assertNotEqual(r1, bytes(img[0xD8000:0xDC000]))
        self.assertTrue(S.safe_end(loader, lambda m: None))

    def test_partial_sector_stale(self):
        img = build_image()
        dev = device(img)
        dev.fail_sectors[0xE0000] = (2, {0, 5, 31})
        dev.fail_sectors[0x10000] = (1, set(range(2, 32)))       # zero sectors of fw0_para stay stale
        data, _, ended = run_mock_session(dev, 0x0, 0x100000)
        self.assertEqual(data, bytes(img[:0x100000]))
        self.assertTrue(ended)

    def test_erased_regions_need_decoys(self):
        """nvram regions are mostly 0xFF; neighbouring blocks are identical, so decoys are required."""
        img = build_image()
        dev = device(img)
        dev.fail_reads[0x408000] = 2                             # inside an all-0xFF stretch
        data, dumper, _ = run_mock_session(dev, 0x3D0000, 0xB0000)
        self.assertEqual(data, bytes(img[0x3D0000:0x480000]))
        self.assertGreater(dumper.stats["decoy_reads"], 0)

    def test_bitflip_mismatch_reread(self):
        img = build_image()
        dev = device(img)
        dev.flip_reads[0xD4000] = 1
        dev.flip_reads[0x20000] = 2
        data, dumper, _ = run_mock_session(dev, 0x0, 0x100000)
        self.assertEqual(data, bytes(img[:0x100000]))
        self.assertGreater(dumper.stats["mismatches"], 0)

    def test_persistent_failure_aborts_but_ends_session(self):
        img = build_image()
        dev = device(img)
        dev.fail_reads[0xD8000] = 1000
        with self.assertRaises(DumpError):
            run_mock_session(dev, 0xD0000, 0x20000, max_retries=4)
        self.assertEqual(dev.state, "reset")                      # af sub=1 was still sent
        self.assertEqual(dev.log[-1]["op"], "af")
        self.assertEqual(dev.log[-1]["sub"], 1)

    def test_driver_always_fails(self):
        dev = device()
        dev.is_init_fails = False
        dev.fail_reads = _Always()
        with self.assertRaises(DumpError):
            run_mock_session(dev, 0x10000, 0x8000, max_retries=3)
        self.assertEqual(dev.state, "reset")


class _Always(dict):
    def get(self, k, default=None):
        return 1

    def __setitem__(self, k, v):
        pass


class TestTransportFaults(unittest.TestCase):
    def test_usb_timeout_then_recover(self):
        img = build_image()
        dev = device(img)
        dev.timeout_on_in = {40, 41, 300}
        data, dumper, ended = run_mock_session(dev, 0x0, 0x100000)
        self.assertEqual(data, bytes(img[:0x100000]))
        self.assertTrue(ended)
        self.assertGreater(dumper.stats["transport_resyncs"], 0)

    def test_short_read_then_timeout_resync(self):
        img = build_image()
        dev = device(img, packet_limit=512)
        dev.partial_then_timeout = {120, 500}
        data, dumper, ended = run_mock_session(dev, 0x0, 0x80000)
        self.assertEqual(data, bytes(img[:0x80000]))
        self.assertTrue(ended)
        self.assertGreater(dumper.stats["transport_resyncs"], 0)

    def test_card_init_failure_aborts_with_af(self):
        dev = device()
        dev.is_init_fails = True
        with self.assertRaises(S.SessionError):
            run_mock_session(dev, 0x10000, 0x8000)
        self.assertEqual([r["op"] for r in dev.log if r["stage"] == "loader"], ["connect", "is", "af"])
        self.assertEqual(dev.state, "reset")

    def test_loader_readback_mismatch_does_not_run(self):
        dev = device()
        t = MockTransport(dev)
        rom = S.RomClient(t, lambda m: None)
        orig = rom.ram_read
        rom.ram_read = lambda a, n: b"\0" + orig(a, n)[1:]
        from ..fakeimage import build_fake_loader
        with self.assertRaises(S.SessionError):
            S.start_loader(rom, build_fake_loader(), sleep=lambda s: None, log=lambda m: None)
        self.assertNotIn("run", [r["op"] for r in dev.log])
        self.assertEqual(dev.state, "rom")


class TestCliFailure(TempDirCase):
    def test_cli_abort_keeps_no_final_file(self):
        out = self.path("fail.bin")
        rc, text = self.run_cli(self.mock_args(out, ["--start", "0xd0000", "--length", "0x20000",
                                                     "--max-retries", "3", "--mock-stale", "0xd8000:1000"]))
        self.assertEqual(rc, 3, text)
        self.assertIn("DUMP FAILED", text)
        self.assertIn("session ended: 'af' sub=1 acknowledged", text)
        self.assertFalse(os.path.exists(out))
        self.assertFalse(os.path.exists(out + ".manifest.json"))
        self.assertTrue(os.path.exists(out + ".partial"))

    def test_cli_stale_recovers(self):
        out = self.path("ok.bin")
        rc, text = self.run_cli(self.mock_args(out, ["--length", "0x100000", "--mock-stale", "0x10000:2",
                                                     "--mock-stale", "0xd4000:3", "--mock-packet-limit", "64"]))
        self.assertEqual(rc, 0, text)
        with open(out, "rb") as f:
            self.assertEqual(f.read(), bytes(build_image()[:0x100000]))


if __name__ == "__main__":
    unittest.main()


class TestFuzzNeverSilentlyWrong(unittest.TestCase):
    """Random stale-buffer faults (whole chunk and per sector, repeated): the result is either exactly the
    image or a DumpError. Never wrong data."""

    def test_random_faults(self):
        import random
        img = build_image()
        start, length = 0x3B0000, 0xD0000            # fw0_sys tail, fw0_sdfs, all three nvram regions
        blocks = list(range(start, start + length, C.BLOCK)) + list(C.DEFAULT_DECOY_SEEDS)
        outcomes = {"exact": 0, "aborted": 0}
        for seed in range(40):
            rnd = random.Random(seed)
            dev = device(img)
            for a in rnd.sample(blocks, 12):
                if rnd.random() < 0.5:
                    dev.fail_reads[a] = rnd.randint(1, 4)
                else:
                    dev.fail_sectors[a] = (rnd.randint(1, 4), set(rnd.sample(range(32), rnd.randint(1, 32))))
            for a in rnd.sample(blocks, 3):
                dev.flip_reads[a] = rnd.randint(1, 2)
            try:
                data, _, ended = run_mock_session(dev, start, length, max_retries=6)
            except DumpError:
                outcomes["aborted"] += 1
                self.assertEqual(dev.state, "reset")
                continue
            self.assertTrue(ended)
            self.assertEqual(data, bytes(img[start:start + length]), "seed %d produced wrong data" % seed)
            outcomes["exact"] += 1
        self.assertGreater(outcomes["exact"], 30, outcomes)
