import json
import os
import unittest
import zlib

from .. import constants as C
from ..fakeimage import build_image
from .helpers import TempDirCase, device, run_mock_session


class TestMockDumpApi(unittest.TestCase):
    def test_full_default_range_exact(self):
        img = build_image()
        dev = device(img)
        data, dumper, ended = run_mock_session(dev, C.DEFAULT_START, C.DEFAULT_LENGTH)
        self.assertTrue(ended)
        self.assertEqual(dev.state, "reset")
        self.assertEqual(data, bytes(img[:C.DEFAULT_LENGTH]))
        self.assertEqual(len(dumper.blocks), C.DEFAULT_LENGTH // C.BLOCK)
        for b in dumper.blocks:
            self.assertGreaterEqual(b["reads"], 2)
            self.assertEqual(b["crc32"], zlib.crc32(bytes(img[b["address"]:b["address"] + b["length"]])))

    def test_command_sequence_recorded_and_whitelisted(self):
        dev = device()
        run_mock_session(dev, C.G4_START, C.G4_LENGTH)
        log = dev.log
        rom = [r["op"] for r in log if r["stage"] == "rom"]
        self.assertEqual(rom[0], "inquiry")
        self.assertEqual(rom[-1], "run")
        self.assertEqual(set(rom[1:-1]), {"ram_write", "ram_read"})
        for r in log:
            if r["stage"] == "rom" and r["op"] in ("ram_write", "ram_read"):
                self.assertTrue(C.LOADER_RAM_WINDOW[0] <= r["address"] < C.LOADER_RAM_WINDOW[1])
            if r["stage"] == "rom" and r["op"] == "run":
                self.assertEqual(r["address"], C.LOADER_ENTRY)
        lops = [r for r in log if r["stage"] == "loader"]
        self.assertEqual(lops[0]["op"], "connect")
        self.assertEqual((lops[1]["op"], lops[1]["sub"]), ("is", 1))
        self.assertEqual((lops[-1]["op"], lops[-1]["sub"], lops[-1]["address"]), ("af", 1, 0))
        middle = lops[2:-1]
        self.assertTrue(middle)
        self.assertEqual({r["op"] for r in middle}, {"rs"})
        allowed = set(range(C.G4_START, C.G4_START + C.G4_LENGTH, C.BLOCK)) | set(C.DEFAULT_DECOY_SEEDS)
        for r in middle:
            self.assertIn(r["address"], allowed)
            self.assertEqual(r["length"] % C.SECTOR, 0)
            self.assertLessEqual(r["length"], C.RS_MAX)
        # every target block was read at least twice
        for a in range(C.G4_START, C.G4_START + C.G4_LENGTH, C.BLOCK):
            self.assertGreaterEqual(sum(1 for r in middle if r["address"] == a), 2)
        self.assertNotIn("hung", dev.state)

    def test_short_packets_64(self):
        img = build_image()
        dev = device(img, packet_limit=64)
        data, _, ended = run_mock_session(dev, 0x0, 0x40000)
        self.assertTrue(ended)
        self.assertEqual(data, bytes(img[:0x40000]))

    def test_unaligned_tail_block(self):
        img = build_image()
        dev = device(img)
        data, dumper, _ = run_mock_session(dev, 0x3C0000, 0x10000 + 0x600)
        self.assertEqual(data, bytes(img[0x3C0000:0x3D0600]))
        self.assertEqual(dumper.blocks[-1]["length"], 0x600)


class TestMockDumpCli(TempDirCase):
    def test_cli_full_dump_manifest_and_verify(self):
        out = self.path("dump.bin")
        rc, text = self.run_cli(self.mock_args(out))
        self.assertEqual(rc, 0, text)
        self.assertTrue(os.path.isfile(out))
        self.assertFalse(os.path.exists(out + ".partial"))
        with open(out, "rb") as f:
            data = f.read()
        self.assertEqual(data, bytes(build_image()[:C.DEFAULT_LENGTH]))
        with open(out + ".manifest.json") as f:
            m = json.load(f)
        import hashlib
        self.assertEqual(m["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(m["status"], "COMPLETE")
        self.assertEqual(m["transport"], "mock")
        self.assertIsNone(m["approval_step"])
        self.assertTrue(m["session_ended_with_af1"])
        self.assertEqual(len(m["blocks"]), C.DEFAULT_LENGTH // C.BLOCK)
        for b in m["blocks"]:
            a = int(b["address"], 0)
            self.assertEqual(int(b["crc32"], 0), zlib.crc32(data[a:a + b["length"]]))
        self.assertEqual(m["verify"]["result"], "PASS")
        self.assertIn("RESULT: PASS", text)
        self.assertIn("ACPT CRC equals expected 0x6250fcaa", text)
        # standalone verify with the manifest
        rc2, text2 = self.run_cli(["verify", out, "--manifest", out + ".manifest.json"])
        self.assertEqual(rc2, 0, text2)
        self.assertIn("PASS manifest sha256/size match the file", text2)

    def test_cli_g4_range_with_param_compare(self):
        from ..formats import build_acpt
        pr = self.path("param_raw.bin")
        with open(pr, "wb") as f:
            f.write(build_acpt())
        out = self.path("g4.bin")
        rc, text = self.run_cli(self.mock_args(out, ["--start", "0x10000", "--length", "0x8000",
                                                     "--param-raw", pr]))
        self.assertEqual(rc, 0, text)
        self.assertIn("PASS 0x10000+0x400 byte-identical to param_raw.bin", text)
        self.assertIn("SKIP fw0_sys", text)

    def test_cli_plan(self):
        rc, text = self.run_cli(["plan"])
        self.assertEqual(rc, 0, text)
        self.assertIn("loader opcodes used: af, connect, is, rs", text)
        self.assertIn("device end state: reset", text)


if __name__ == "__main__":
    unittest.main()
