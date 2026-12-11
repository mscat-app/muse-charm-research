"""Step G6b: proof pattern once, witnessed read-back, restore the original. Mock only."""
import json
import unittest

from .test_canary import ADDR, LEN, TABLE, CanaryCase, safe_block
from .. import canary as K
from .. import cli
from .. import safety
from .. import wire as W


class TestG6bSession(CanaryCase):
    def run_g6b(self, **kw):
        return self.run_canary(prove_persistence=True, **kw)

    def test_pattern_reaches_card_then_original_restored(self):
        out = self.path("g6b.bin")
        rc, text = self.run_g6b(out=out)
        self.assertEqual(rc, K.EXIT_OK, text)
        pat = K.proof_pattern(LEN)
        self.assertEqual([w["data"] for w in self.dev.writes], [pat, self.block])
        self.assertEqual(self.dev.storage(ADDR, LEN), self.block)
        self.assertEqual(self.dev.state, "reset")
        self.assertIn("the write REACHED the card", text)
        res = json.load(open(out + ".result.json"))
        self.assertEqual((res["outcome"], res["persisted"], res["write_count"]), ("VERIFIED", True, 2))
        self.assertEqual(json.load(open(out + ".manifest.json"))["step"], "G6b")

    def test_dropped_proof_write_is_reported_not_persisted(self):
        self.dev.fail_writes = 1                         # the proof write never reaches the card
        rc, text = self.run_g6b()
        self.assertEqual(rc, K.EXIT_NOT_PERSISTED, text)
        self.assertEqual(len(self.dev.writes), 1)         # no restore write needed
        self.assertEqual(self.dev.storage(ADDR, LEN), self.block)
        self.assertEqual(self.dev.state, "reset")

    def test_corrupt_proof_write_still_restores(self):
        self.dev.corrupt_writes = 1
        rc, text = self.run_g6b()
        self.assertEqual(self.dev.storage(ADDR, LEN), self.block, text)
        self.assertEqual(self.dev.state, "reset")
        self.assertNotEqual(rc, K.EXIT_OK)               # persistence not proven
        self.assertIn("matches neither", text)

    def test_failed_restore_write_is_retried(self):
        orig = self.dev._card_write
        calls = {"n": 0}

        def flaky(addr, data):
            calls["n"] += 1
            if calls["n"] == 2:                          # the first restore write is lost
                self.dev.writes.append({"address": addr, "length": len(data), "data": bytes(data)})
                return
            orig(addr, data)
        self.dev._card_write = flaky
        rc, text = self.run_g6b()
        self.assertEqual(rc, K.EXIT_OK, text)
        self.assertEqual(self.dev.storage(ADDR, LEN), self.block)
        self.assertIn("restore write 2", text)

    def test_real_needs_the_g6b_flag(self):
        with self.assertRaises(safety.Refused):
            cli.cmd_canary(self.args(real=True, prove_persistence=True, i_have_user_approval_for_G6=True),
                           log=lambda m: None)
        with self.assertRaises(safety.Refused):
            cli.cmd_canary(self.args(real=True, i_have_user_approval_for_G6=True, i_have_user_approval_for_G6b=True),
                           log=lambda m: None)


class TestG6bGuard(unittest.TestCase):
    def setUp(self):
        self.block = safe_block()
        self.policy = K.CanaryWritePolicy(frozenset(TABLE), prove=True)
        self.g = W.OutboundGuard("loader", profile="g6", write_policy=self.policy)
        self.g.check(W.encode_loader(b"is", sub=1))
        for _ in range(2):
            self.g.check(W.encode_loader(b"rs", length=LEN, address=ADDR))
            self.policy.observe_reply(ADDR, LEN, self.block)
        self.policy.set_reference(ADDR, self.block)
        self.pat = K.proof_pattern(LEN)

    def send(self, payload):
        self.policy.precheck(ADDR, payload)
        self.g.check(K.encode_canary_write(ADDR, LEN))
        for o in range(0, LEN, 64):
            self.g.check(payload[o:o + 64])

    def test_pattern_has_no_command_codes_and_differs_everywhere(self):
        self.assertEqual(K.command_hazards(self.pat, frozenset(TABLE)), [])
        self.assertTrue(all(b >= 0x80 for b in self.pat))
        self.assertEqual(len(K.proof_pattern(LEN)), LEN)

    def test_original_first_is_refused(self):
        with self.assertRaises(W.ForbiddenOpcode):
            self.policy.precheck(ADDR, self.block)

    def test_pattern_once_then_only_original(self):
        self.send(self.pat)
        with self.assertRaises(W.ForbiddenOpcode):
            self.policy.precheck(ADDR, self.pat)          # a second pattern write is refused
        self.send(self.block)
        self.send(self.block)

    def test_other_payload_refused_in_data_phase(self):
        self.g.check(K.encode_canary_write(ADDR, LEN))
        bad = bytearray(self.pat[:64])
        bad[0] ^= 1
        with self.assertRaises(W.ForbiddenOpcode):
            self.g.check(bytes(bad))

    def test_budget_pattern_plus_rewrites(self):
        self.send(self.pat)
        for _ in range(self.policy.max_writes - 1):
            self.send(self.block)
        with self.assertRaises(W.ForbiddenOpcode):
            self.policy.precheck(ADDR, self.block)

    def test_same_bytes_mode_still_refuses_the_pattern(self):
        p = K.CanaryWritePolicy(frozenset(TABLE))
        g = W.OutboundGuard("loader", profile="g6", write_policy=p)
        g.check(W.encode_loader(b"is", sub=1))
        for _ in range(2):
            p.observe_reply(ADDR, LEN, self.block)
        p.set_reference(ADDR, self.block)
        with self.assertRaises(W.ForbiddenOpcode):
            p.precheck(ADDR, self.pat)
