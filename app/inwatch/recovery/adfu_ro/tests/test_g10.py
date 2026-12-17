"""Step G10 (patched fw0_sys blocks via ADFU, apply / revert, rollback on failure). Mock only."""
import argparse
import hashlib
import json
from unittest import mock as um

from .test_canary import ADDR, RecTransport, safe_block
from .test_g8 import CODES, FakeClock, G8Case, synthetic_sys
from .. import canary as K
from .. import cli
from .. import constants as C
from .. import patchwrite as P
from .. import safety
from .. import wire as W

BASE = C.G8_REGION[0]


def synthetic_image(src):
    """The backup with a change in each pinned block; the header block also gains a loader command code."""
    img = bytearray(src)
    for i, a in enumerate(C.G10_BLOCKS):
        o = a - BASE + 0x100 + 16 * i
        img[o] ^= 0x5A
    o = 0xD2000 - BASE + 0x400
    img[o:o + 2] = b"rs"
    return bytes(img)


class G10Case(G8Case):
    def setUp(self):
        G8Case.setUp(self)
        self.src = synthetic_sys()
        self.img = synthetic_image(self.src)
        for name, val in (("G8_SOURCE_SHA256", hashlib.sha256(self.src).hexdigest()),
                          ("G10_IMAGE_SHA256", hashlib.sha256(self.img).hexdigest())):
            p = um.patch.object(C, name, val)
            p.start()
            self.addCleanup(p.stop)
        dump = bytearray(BASE + C.G8_REGION[1])
        dump[BASE:] = self.src
        self.source, self.image = self.path("g5.bin"), self.path("img.bin")
        with open(self.source, "wb") as f:
            f.write(bytes(dump))
        with open(self.image, "wb") as f:
            f.write(self.img)
        self.n = 0

    def card(self):
        return self.dev.storage(BASE, C.G8_REGION[1])

    def reenter(self):
        """Model the next AT+WRX=adfu: the same card, ROM ADFU again, loader RAM and driver state cleared."""
        d = self.dev
        d.state, d.driver, d._after_af, d._hs, d.out = "rom", None, None, 0, []
        d.ram = bytearray(len(d.ram))

    def run_patch(self, direction="apply", clock=None, budget=200.0):
        if self.n:
            self.reenter()
        self.n += 1
        out = self.path("p%d.json" % self.n)
        a = argparse.Namespace(direction=direction, loader=self.loader_path, loader_patch="dt-emmc",
                               source=self.source, image=self.image, out=out, max_retries=8, real=False,
                               i_have_user_approval_for_G10=False, wait=0.0, mock_loader_sha256=self.loader_sha,
                               mock_budget_ms=budget)

        def factory(policy):
            self.t = RecTransport(self.dev, policy)
            return self.t
        rc = cli.cmd_patch(a, log=self.log, transport_factory=factory, sleep=lambda s: None,
                           clock=clock or FakeClock())
        return rc, json.load(open(out))


class TestApplyRevert(G10Case):
    def setUp(self):
        G10Case.setUp(self)
        self.dev.seed(BASE, self.src)

    def test_apply_writes_only_the_pinned_blocks_in_order(self):
        rc, res = self.run_patch("apply")
        self.assertEqual(rc, P.EXIT_OK, self.text())
        self.assertEqual(res["outcome"], "DONE")
        self.assertTrue(res["final_check"])
        self.assertEqual(self.card(), self.img)
        self.assertEqual([w["address"] for w in self.dev.writes], list(C.G10_BLOCKS))
        self.assertEqual(self.dev.writes[-1]["address"], 0x33E000)      # the require pointer goes last
        self.assertEqual(self.stray(), [])
        self.assertEqual(self.dev.state, "reset")

    def test_apply_again_skips_everything(self):
        self.run_patch("apply")
        before = len(self.dev.writes)
        rc, res = self.run_patch("apply")
        self.assertEqual(rc, P.EXIT_OK, self.text())
        self.assertEqual(len(self.dev.writes), before)
        self.assertTrue(all(r["before"] == "ALREADY_TARGET" for r in res["log"]))

    def test_revert_restores_the_backup_in_reverse_order(self):
        self.run_patch("apply")
        self.dev.writes.clear()
        rc, res = self.run_patch("revert")
        self.assertEqual(rc, P.EXIT_OK, self.text())
        self.assertEqual(self.card(), self.src)
        self.assertEqual([w["address"] for w in self.dev.writes], list(reversed(C.G10_BLOCKS)))
        self.assertEqual(self.dev.writes[0]["address"], 0x33E000)       # the require pointer goes first

    def test_unexpected_block_stops_and_rolls_back_touched_blocks(self):
        a = C.G10_BLOCKS[2]
        odd = bytearray(self.src[a - BASE:a - BASE + C.G8_BLOCK])
        odd[7] ^= 1
        self.dev.seed(a, bytes(odd))
        rc, res = self.run_patch("apply")
        self.assertEqual(rc, P.EXIT_CARD_DIFFERS, self.text())
        self.assertEqual(res["outcome"], "CARD_DIFFERS")
        self.assertNotIn(a, [w["address"] for w in self.dev.writes if w["data"] != self.src[w["address"] - BASE:][:C.G8_BLOCK]])
        self.assertTrue(res["rollback"]["ok"])
        expect = bytearray(self.src)
        expect[a - BASE:a - BASE + C.G8_BLOCK] = odd
        self.assertEqual(self.card(), bytes(expect))                    # first two blocks put back, third untouched
        self.assertEqual(self.dev.state, "reset")

    def test_failing_block_is_rolled_back(self):
        self.dev.corrupt_writes = 1 + C.G8_MAX_REWRITES                 # every try on the first block is corrupted
        rc, res = self.run_patch("apply")
        self.assertEqual(rc, P.EXIT_STOPPED, self.text())
        self.assertEqual(res["outcome"], "STOPPED")
        self.assertEqual(res["rollback"]["blocks"][0]["result"], "RESTORED")
        self.assertEqual(self.card(), self.src)

    def test_rollback_failure_is_reported(self):
        self.dev.corrupt_writes = 99
        rc, res = self.run_patch("apply")
        self.assertEqual(rc, P.EXIT_ROLLBACK_FAILED, self.text())
        self.assertEqual(res["outcome"], "ROLLBACK_FAILED")
        self.assertIn("restore", self.text())
        self.assertEqual(self.dev.state, "reset")

    def test_host_stall_stops_paced_and_writes_nothing(self):
        clk = FakeClock()
        self.dev.clock, self.dev.idle_budget_s = clk, 0.2
        clk.stall_at[40] = 1.0
        rc, res = self.run_patch("apply", clock=clk)
        self.assertEqual(rc, P.EXIT_STOPPED, self.text())
        self.assertEqual(self.stray(), [])
        self.assertEqual(res["log"][0]["writes"][0]["stopped"], "pacer")
        self.assertEqual(self.dev.writes, [])
        self.assertEqual(self.card(), self.src)
        self.assertEqual(self.dev.state, "reset")


class TestPolicy(G10Case):
    def test_refusals(self):
        pol = P.PatchWritePolicy(CODES, self.src, self.img, max_writes=4)
        a = C.G10_BLOCKS[0]
        good = pol.part("patched", a)
        with self.assertRaises(W.ForbiddenOpcode):
            pol.precheck(a, good)                                       # no 'is' sub=1 yet
        pol.storage_bound = True
        pol.precheck(a, good)
        pol.precheck(a, pol.part("backup", a))
        other = bytearray(good); other[0] ^= 0xFF
        with self.assertRaises(W.ForbiddenOpcode):
            pol.precheck(a, bytes(other))                               # neither image
        b = C.G8_TARGETS[0][0] + C.G8_BLOCK                             # a fw0_sys block that is not pinned
        with self.assertRaises(W.ForbiddenOpcode):
            pol.precheck(b, self.src[b - BASE:b - BASE + C.G8_BLOCK])
        with self.assertRaises(W.ForbiddenOpcode):
            pol.precheck(ADDR, safe_block())

    def test_images_must_differ_exactly_in_the_pinned_blocks(self):
        img = bytearray(self.img)
        img[0x10000] ^= 1                                               # an extra difference elsewhere
        with um.patch.object(C, "G10_IMAGE_SHA256", hashlib.sha256(bytes(img)).hexdigest()):
            with self.assertRaises(W.ForbiddenOpcode):
                P.PatchWritePolicy(CODES, self.src, bytes(img), max_writes=4)
        with self.assertRaises(W.ForbiddenOpcode):
            P.PatchWritePolicy(CODES, self.src, self.img[:-1] + b"x", max_writes=4)

    def test_wrong_image_file_is_refused(self):
        with self.assertRaises(safety.Refused):
            P.load_image(self.src)

    def test_real_needs_its_own_flag(self):
        with self.assertRaises(safety.Refused):
            safety.approve_g10(True, False)
        with self.assertRaises(safety.Refused):
            safety.approve_g10(False, True)
        self.assertIsNone(safety.approve_g10(False, False))
