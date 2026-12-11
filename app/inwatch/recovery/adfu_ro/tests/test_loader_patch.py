"""In-memory loader patch (dt-emmc). The real loader is not in the repo: set ADFU_RO_LOADER to test with it."""
import hashlib
import os
import unittest

from .. import constants as C
from .. import safety


class LoaderPatchTest(unittest.TestCase):
    def test_unknown_patch_refused(self):
        with self.assertRaises(safety.Refused):
            safety.patch_loader(b"x" * 100, "no-such-patch")

    def test_non_stock_loader_refused(self):
        with self.assertRaises(safety.Refused):
            safety.patch_loader(b"\0" * 0x3000, "dt-emmc")

    def test_patch_table_shape(self):
        for off, old, new in C.LOADER_PATCHES["dt-emmc"]["edits"]:
            self.assertEqual(len(bytes.fromhex(old)), len(bytes.fromhex(new)))
            self.assertLess(off, 0x3000)
        self.assertEqual(len(C.LOADER_PATCHES["dt-emmc"]["edits"]), 4)

    @unittest.skipUnless(os.environ.get("ADFU_RO_LOADER"), "set ADFU_RO_LOADER to the stock adfus_u.bin")
    def test_real_loader(self):
        blob = safety.check_loader(os.environ["ADFU_RO_LOADER"])
        out = safety.patch_loader(blob, "dt-emmc")
        self.assertEqual(hashlib.sha256(out).hexdigest(), C.LOADER_PATCHES["dt-emmc"]["sha256"])
        diff = [i for i in range(len(blob)) if blob[i] != out[i]]
        self.assertEqual(len(diff), 8)                     # 3 + 3 (each bl -> nop;nop) + 1 + 1 bytes differ
        self.assertTrue(all(0x2C48 <= i < 0x2CDA for i in diff))
        self.assertEqual(len(out), len(blob))
