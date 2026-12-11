"""Refusals happen before any device contact; --real is impossible without an exact approval flag."""
import hashlib
import os
import sys
import unittest
from unittest import mock

from .. import constants as C
from .. import safety
from .. import transport as T
from ..fakeimage import build_fake_lark_loader
from .helpers import TempDirCase


class TestOutputPath(TempDirCase):
    def test_existing_file_refused(self):
        out = self.path("exists.bin")
        open(out, "wb").close()
        rc, text = self.run_cli(self.mock_args(out))
        self.assertEqual(rc, 2)
        self.assertIn("refusing to overwrite", text)
        self.assertEqual(os.path.getsize(out), 0)

    def test_existing_companion_refused(self):
        out = self.path("x.bin")
        open(out + ".manifest.json", "w").close()
        with self.assertRaises(safety.Refused):
            safety.check_output_path(out)

    def test_dev_and_volumes_refused(self):
        for p in ("/dev/null", "/dev/disk4", "/dev/rdisk4", "/Volumes/X/dump.bin", "/Volumes", "/dev"):
            with self.assertRaises(safety.Refused, msg=p):
                safety.check_output_path(p)
            rc, text = self.run_cli(self.mock_args(p))
            self.assertEqual(rc, 2, p)
            self.assertIn("REFUSED", text)

    def test_symlink_into_dev_refused(self):
        link = self.path("devlink")
        os.symlink("/dev", link)
        with self.assertRaises(safety.Refused):
            safety.check_output_path(os.path.join(link, "foo.bin"))
        link2 = self.path("nulllink.bin")
        os.symlink("/dev/null", link2)
        with self.assertRaises(safety.Refused):
            safety.check_output_path(link2)
        broken = self.path("broken.bin")
        os.symlink(self.path("nowhere"), broken)
        with self.assertRaises(safety.Refused):
            safety.check_output_path(broken)

    def test_missing_parent_refused(self):
        with self.assertRaises(safety.Refused):
            safety.check_output_path(self.path("no/such/dir/x.bin"))


class TestLoader(TempDirCase):
    def test_wrong_hash_refused(self):
        out = self.path("o.bin")
        # without the mock-only override the fake loader does not match the leopard hash
        rc, text = self.run_cli(["dump", "--loader", self.loader_path, "--out", out])
        self.assertEqual(rc, 2)
        self.assertIn("is not the leopard adfus_u.bin", text)
        self.assertFalse(os.path.exists(out))
        self.assertFalse(os.path.exists(out + ".partial"))

    def test_lark_literals_refused(self):
        p = self.path("lark.bin")
        blob = build_fake_lark_loader()
        with open(p, "wb") as f:
            f.write(blob)
        with self.assertRaises(safety.Refused) as cm:
            safety.check_loader(p, hashlib.sha256(blob).hexdigest())
        self.assertIn("lark", str(cm.exception))

    def test_known_bad_hash_refused_by_name(self):
        with mock.patch.dict(C.KNOWN_BAD_LOADERS, {self.loader_sha: "lark test entry"}):
            with self.assertRaises(safety.Refused) as cm:
                safety.check_loader(self.loader_path, self.loader_sha)
        self.assertIn("lark test entry", str(cm.exception))

    def test_frozen_hash_value(self):
        self.assertEqual(C.LEOPARD_LOADER_SHA256,
                         "c17c6f67cd5b6a86ed2e5e96dbebe60384d185aa77e6447ddc47339a467580c5")

    @unittest.skipUnless(os.environ.get("ADFU_RO_LEOPARD_LOADER"), "set ADFU_RO_LEOPARD_LOADER to the real file")
    def test_real_leopard_loader_accepted(self):
        blob = safety.check_loader(os.environ["ADFU_RO_LEOPARD_LOADER"])
        self.assertEqual(len(blob), C.LEOPARD_LOADER_SIZE)

    def test_mock_override_rejected_with_real(self):
        out = self.path("o.bin")
        rc, text = self.run_cli(self.mock_args(out, ["--real", "--i-have-user-approval-for-G4",
                                                     "--start", "0x10000", "--length", "0x8000"]))
        self.assertEqual(rc, 2)
        self.assertIn("--mock-* options cannot be combined with --real", text)


class TestRealApproval(TempDirCase):
    def _real(self, out, flags, rng=("--start", "0x10000", "--length", "0x8000")):
        # a correctly hashed loader is needed to get past the loader check: pretend the fake one is leopard
        with mock.patch.object(C, "LEOPARD_LOADER_SHA256", self.loader_sha):
            return self.run_cli(["dump", "--loader", self.loader_path, "--out", out, "--real"]
                                + list(flags) + list(rng))

    def test_real_without_flag_refused(self):
        out = self.path("r.bin")
        rc, text = self._real(out, [])
        self.assertEqual(rc, 2)
        self.assertIn("--real needs an explicit approval flag", text)
        self.assertFalse(os.path.exists(out + ".partial"))
        self.assertNotIn("usb", sys.modules)

    def test_both_flags_refused(self):
        rc, text = self._real(self.path("r.bin"), ["--i-have-user-approval-for-G4", "--i-have-user-approval-for-G5"])
        self.assertEqual(rc, 2)
        self.assertIn("exactly one", text)

    def test_g4_scope_enforced(self):
        rc, text = self._real(self.path("r.bin"), ["--i-have-user-approval-for-G4"], ("--start", "0", "--length",
                                                                                     "0x480000"))
        self.assertEqual(rc, 2)
        self.assertIn("outside the G4 scope", text)

    def test_g5_scope_enforced(self):
        rc, text = self._real(self.path("r.bin"), ["--i-have-user-approval-for-G5"],
                              ("--start", "0xd500000", "--length", "0x4000"))
        self.assertEqual(rc, 2)
        self.assertIn("outside the G5 scope", text)

    def test_flag_without_real_refused(self):
        rc, text = self.run_cli(self.mock_args(self.path("m.bin"), ["--i-have-user-approval-for-G5"]))
        self.assertEqual(rc, 2)
        self.assertIn("only accepted together with --real", text)

    def test_approved_real_reaches_lazy_import_only(self):
        """With --real and a valid flag the tool tries the lazy pyusb import; the test import blocker refuses it,
        proving that no other code path reached any device."""
        out = self.path("r.bin")
        rc, text = self._real(out, ["--i-have-user-approval-for-G4"])
        self.assertEqual(rc, 2)
        self.assertIn("pyusb is not installed", text)
        self.assertFalse(os.path.exists(out + ".partial"))
        self.assertNotIn("usb", sys.modules)

    def test_end_session_requires_real_and_flag(self):
        rc, text = self.run_cli(["end-session"])
        self.assertEqual(rc, 2)
        rc, text = self.run_cli(["end-session", "--real"])
        self.assertEqual(rc, 2)
        self.assertIn("approval flag", text)

    def test_usbtransport_needs_token(self):
        with self.assertRaises(PermissionError):
            T.UsbTransport(None)
        with self.assertRaises(PermissionError):
            T.RealDeviceApproval("G4", object())
        with self.assertRaises(PermissionError):
            T._make_approval("G7")                 # unknown step (G6 exists since the write-path canary)
        with self.assertRaises(PermissionError):
            T.RealDeviceApproval("G6", object())
        self.assertNotIn("usb", sys.modules)


if __name__ == "__main__":
    unittest.main()
