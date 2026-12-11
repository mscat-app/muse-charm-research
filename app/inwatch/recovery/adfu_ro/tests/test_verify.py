import os
import sys
import unittest

from .. import constants as C
from .. import formats as F
from .. import verify as V
from ..fakeimage import FAKE_SECRET_VALUES, build_fake_app, build_image
from .helpers import TempDirCase


def _dump(img, end=C.DEFAULT_LENGTH):
    return bytes(img[:end])


class TestFormats(unittest.TestCase):
    def test_synthetic_acpt_reproduces_unit_crc(self):
        """The DT partition list in constants.py rebuilds a table whose CRC equals this unit's 0x6250FCAA."""
        t = F.parse_acpt(F.build_acpt())
        self.assertEqual(t["crc_calc"], C.ACPT_EXPECTED_CRC)
        self.assertEqual(t["count"], 22)
        self.assertEqual(t["table_size"], 0x2E8)

    def test_acth_roundtrip(self):
        img = F.build_acth("x", 1, 2, b"\x01\x02\x03\x04" * 100)
        r = F.check_acth(img)
        self.assertTrue(r["ok"])
        bad = bytearray(img)
        bad[0x210] ^= 1
        self.assertFalse(F.check_acth(bytes(bad))["data_sum_ok"])
        z = F.check_acth(F.build_acth("x", 1, 2, b"\0" * 64, zero_img_size=True))
        self.assertFalse(z["ok"])
        self.assertEqual(z["state"], "data-size-zero")


class TestVerify(unittest.TestCase):
    def test_clean_image_passes(self):
        rep = V.verify(_dump(build_image()))
        self.assertFalse(rep.failed, rep.text())

    def test_acpt_crc_mismatch_fails(self):
        img = build_image()
        img[C.ACPT_OFFSET + 0x20] ^= 0xFF
        rep = V.verify(_dump(img))
        self.assertTrue(rep.failed)
        self.assertIn("FAIL ACPT CRC", rep.text())

    def test_expected_crc_configurable(self):
        rep = V.verify(_dump(build_image()), expected_acpt_crc=0x12345678)
        self.assertTrue(rep.failed)
        rep = V.verify(_dump(build_image()), expected_acpt_crc=None)
        self.assertFalse(rep.failed)

    def test_app_corruption_fails(self):
        img = build_image()
        img[0xD2000 + 0x1000] ^= 0x01
        rep = V.verify(_dump(img))
        self.assertIn("FAIL fw0_sys @0xd2000", rep.text())

    def test_empty_recovery_is_warning(self):
        rep = V.verify(_dump(build_image(rec="empty")))
        self.assertFalse(rep.failed, rep.text())
        self.assertIn("WARN fw0_rec @0x28000: no ACTH image (erased-0xff)", rep.text())
        rep = V.verify(_dump(build_image(rec="badsum")))
        self.assertTrue(rep.failed)

    def test_nvram_crc_failure(self):
        rep = V.verify(_dump(build_image(corrupt_nvram_item=True)))
        self.assertTrue(rep.failed)
        self.assertIn("FAIL nvram_user", rep.text())

    def test_secret_values_never_printed(self):
        rep = V.verify(_dump(build_image()))
        text = rep.text() + repr(rep.as_dict())
        for v in FAKE_SECRET_VALUES.values():
            self.assertNotIn(v.decode("latin1"), text)
            self.assertNotIn(v.hex(), text)
        self.assertIn("BT_MAC=present", text)
        self.assertIn("yzl_auth=present", text)

    def test_stock_comparisons(self):
        app = build_fake_app(23)                  # what build_image(seed=1) puts at fw0_sys
        img = build_image(app=app)
        rep = V.verify(_dump(img), stock_app=app, param_raw=F.build_acpt())
        self.assertIn("PASS fw0_sys @0xd2000 contains the stock app.bin", rep.text())
        self.assertIn("PASS 0x10000+0x400 byte-identical to param_raw.bin", rep.text())
        other = bytearray(app)
        other[0x5000] ^= 1
        rep = V.verify(_dump(img), stock_app=bytes(other))
        self.assertIn("FAIL fw0_sys @0xd2000 differs from stock app.bin", rep.text())
        self.assertIn("first difference at +0x5000", rep.text())

    def test_partial_dump_base(self):
        img = build_image()
        rep = V.verify(bytes(img[0x10000:0x18000]), base=0x10000)
        self.assertFalse(rep.failed, rep.text())
        self.assertIn("SKIP fw0_sys", rep.text())


class TestVerifyCli(TempDirCase):
    def test_cli_verify_json(self):
        p = self.path("img.bin")
        with open(p, "wb") as f:
            f.write(_dump(build_image()))
        rc, text = self.run_cli(["verify", p, "--json"])
        self.assertEqual(rc, 0, text)
        self.assertIn('"result": "PASS"', text)
        bad = bytearray(_dump(build_image()))
        bad[C.ACPT_OFFSET + 0x30] ^= 1
        with open(self.path("bad.bin"), "wb") as f:
            f.write(bad)
        rc, text = self.run_cli(["verify", self.path("bad.bin")])
        self.assertEqual(rc, 5)


class TestNoUsbImported(unittest.TestCase):
    def test_usb_never_in_sys_modules(self):
        self.assertNotIn("usb", sys.modules)
        self.assertFalse(any(m == "usb" or m.startswith("usb.") for m in sys.modules))


if __name__ == "__main__":
    unittest.main()
