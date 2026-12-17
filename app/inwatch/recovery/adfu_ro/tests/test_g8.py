"""Steps G8a (receive-timeout measurement) and G8 (paced fw0_sys rehearsal). Mock only."""
import argparse
import hashlib
import json
import random
import unittest
from unittest import mock as um

from .helpers import TempDirCase, device
from .test_canary import ADDR, LEN, TABLE, RecTransport, loader_with_table, safe_block
from .. import canary as K
from .. import cli
from .. import constants as C
from .. import restore as R
from .. import safety
from .. import wire as W

CODES = frozenset(TABLE)


class FakeClock:
    """Monotonic fake clock: each call advances `step` seconds; stall_at = {call number: extra seconds}."""

    def __init__(self, step=0.0001, stall_at=None):
        self.t, self.n, self.step, self.stall_at = 100.0, 0, step, dict(stall_at or {})

    def __call__(self):
        self.n += 1
        self.t += self.step + self.stall_at.pop(self.n, 0.0)
        return self.t


def synthetic_sys(seed=5, hazards=6):
    """A fake fw0_sys: random bytes without command codes, then `hazards` blocks get one command code each."""
    rnd = random.Random(seed)
    src = bytearray(rnd.randbytes(C.G8_REGION[1]))
    for o in K.command_hazards(src, CODES):
        src[o] = 0xFF
    for i in range(hazards):
        o = (i * 29 + 3) * C.G8_BLOCK + 0x200
        src[o:o + 2] = b"es"
    return bytes(src)


class TestPacer(unittest.TestCase):
    def test_gap_over_limit_stops(self):
        clk = FakeClock(step=0.001, stall_at={4: 0.5})
        p = K.DataPhasePacer(0.05, 0.05, clk)
        p.start()
        p.before(); p.after(64)                          # call 2, 3
        with self.assertRaises(K.DataPhaseStalled):
            p.before()                                   # call 4: 0.5 s gap

    def test_idle_accumulates_within_a_piece_and_resets(self):
        clk = FakeClock(step=0.004)
        p = K.DataPhasePacer(0.03, 0.03, clk, piece=1024)
        p.start()
        with self.assertRaises(K.DataPhaseStalled):
            for _ in range(10):                          # 10 gaps of ~4 ms inside one 1 KiB piece > 30 ms
                p.before(); p.after(64)
        p = K.DataPhasePacer(0.03, 0.03, FakeClock(step=0.004), piece=128)
        p.start()
        for _ in range(8):                               # pieces of two transfers: never more than ~16 ms
            p.before(); p.after(64)

    def test_limits_from_budget(self):
        p = K.DataPhasePacer.from_budget_ms(200.0)
        self.assertAlmostEqual(p.max_gap_s, 0.05)
        with self.assertRaises(ValueError):
            K.DataPhasePacer(0, 1)


class G8Case(TempDirCase):
    def setUp(self):
        TempDirCase.setUp(self)
        self.loader_blob = loader_with_table()
        with open(self.loader_path, "wb") as f:
            f.write(self.loader_blob)
        self.loader_sha = hashlib.sha256(self.loader_blob).hexdigest()
        self.dev = device()
        self.lines = []
        self.log = lambda m: self.lines.append(str(m))

    def text(self):
        return "\n".join(self.lines)

    def stray(self):
        return [r for r in self.dev.log if r.get("op") == "stray-data-as-command"]


class TestMeasure(G8Case):
    def setUp(self):
        G8Case.setUp(self)
        self.block = safe_block()
        self.dev.seed(ADDR, self.block)

    def run_measure(self, clock=None):
        a = argparse.Namespace(loader=self.loader_path, loader_patch="dt-emmc", out=self.path("m.bin"), real=False,
                               i_have_user_approval_for_G8a=False, wait=0.0, max_retries=8,
                               mock_loader_sha256=self.loader_sha)

        def factory(policy):
            self.t = RecTransport(self.dev, policy)
            return self.t
        return cli.cmd_measure(a, log=self.log, transport_factory=factory, sleep=lambda s: None,
                               clock=clock or FakeClock())

    def test_cut_short_trials_write_nothing(self):
        rc = self.run_measure()
        self.assertEqual(rc, K.EXIT_OK, self.text())
        self.assertEqual(self.dev.writes, [])                       # a short receive never reaches the card
        self.assertEqual(self.dev.storage(ADDR, LEN), self.block)
        self.assertEqual(self.dev.state, "reset")
        res = json.load(open(self.path("m.bin") + ".result.json"))
        self.assertEqual(res["outcome"], "MEASURED")
        self.assertEqual(len(res["trials"]), len(C.G8A_STOP_POINTS) * C.G8A_REPEATS)
        self.assertTrue(all(tr["status"] == "0x030000aa" and tr["block_unchanged"] for tr in res["trials"]))
        self.assertEqual([tr["sent"] for tr in res["trials"][::2]], list(C.G8A_STOP_POINTS))
        # only the proof pattern was ever sent as data, never anything with a command code
        pat = K.proof_pattern(LEN)
        for p in self.t.sent:
            if len(p) == C.G6_WRITE_XFER:
                self.assertIn(p, pat)

    def test_loader_that_never_times_out_is_finished_and_restored(self):
        self.dev.receive_waits_forever = True
        rc = self.run_measure()
        self.assertEqual(rc, K.EXIT_NOT_PERSISTED, self.text())
        self.assertEqual(self.dev.storage(ADDR, LEN), self.block)  # pattern written, then the original restored
        self.assertEqual([w["data"] for w in self.dev.writes], [K.proof_pattern(LEN), self.block])
        res = json.load(open(self.path("m.bin") + ".result.json"))
        self.assertEqual((res["outcome"], res["restored"]), ("NO_TIMEOUT", True))
        self.assertEqual(self.dev.state, "reset")

    def test_real_needs_its_own_flag(self):
        with self.assertRaises(safety.Refused):
            safety.approve_g8a(True, False)
        with self.assertRaises(safety.Refused):
            safety.approve_g8a(False, True)
        self.assertIsNone(safety.approve_g8a(False, False))


class TestRestore(G8Case):
    def setUp(self):
        G8Case.setUp(self)
        self.src = synthetic_sys()
        self.sha = hashlib.sha256(self.src).hexdigest()
        self.patch = um.patch.object(C, "G8_SOURCE_SHA256", self.sha)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.dev.seed(C.G8_REGION[0], self.src)
        dump = bytearray(C.G8_REGION[0] + C.G8_REGION[1])
        dump[C.G8_REGION[0]:] = self.src
        self.source = self.path("g5.bin")
        with open(self.source, "wb") as f:
            f.write(bytes(dump))

    def run_restore(self, clock=None, limit=None, budget=200.0):
        a = argparse.Namespace(loader=self.loader_path, loader_patch="dt-emmc", source=self.source,
                               out=self.path("r.json"), limit_blocks=limit, max_retries=8, real=False,
                               i_have_user_approval_for_G8=False, wait=0.0, mock_loader_sha256=self.loader_sha,
                               mock_budget_ms=budget)

        def factory(policy):
            self.t = RecTransport(self.dev, policy)
            return self.t
        rc = cli.cmd_restore(a, log=self.log, transport_factory=factory, sleep=lambda s: None,
                             clock=clock or FakeClock())
        return rc, json.load(open(self.path("r.json")))

    def test_full_rehearsal_changes_nothing_and_ends(self):
        rc, res = self.run_restore()
        self.assertEqual(rc, R.EXIT_OK, self.text())
        self.assertEqual((res["outcome"], res["blocks_done"]), ("VERIFIED", len(C.G8_TARGETS)))
        self.assertEqual(res["blocks_with_command_codes"], 6)
        self.assertEqual(self.dev.storage(C.G8_REGION[0], C.G8_REGION[1]), self.src)
        self.assertEqual(len(self.dev.writes), len(C.G8_TARGETS))
        self.assertEqual({(w["address"], w["length"]) for w in self.dev.writes}, set(C.G8_TARGETS))
        # blocks with command codes come last
        risky = [a for (a, n) in C.G8_TARGETS if K.command_hazards(self.src[a - C.G8_REGION[0]:][:n], CODES)]
        self.assertEqual([w["address"] for w in self.dev.writes][-len(risky):], risky)
        self.assertEqual(self.stray(), [])
        self.assertEqual(self.dev.state, "reset")
        self.assertNotIn("es", [r["op"] for r in self.dev.log if r["stage"] == "loader"])

    def test_host_stall_without_pacer_reaches_the_command_parser(self):
        """The hazard model itself: an unpaced write after a long host stall is parsed as commands."""
        clk = FakeClock()
        self.dev.clock, self.dev.idle_budget_s = clk, 0.2
        pol = R.RestoreWritePolicy(CODES, self.src, max_writes=1)
        pol.pacer_required = False
        t = RecTransport(self.dev, pol)
        from .. import session as S
        ldr = K._ObservedLoader(t, self.log, pol)
        S.start_loader(S.RomClient(t, self.log), self.loader_blob, sleep=lambda s: None, log=self.log)
        ldr.connect()
        ldr.storage_init_card()
        a, n = C.G8_TARGETS[0]
        clk.stall_at[clk.n + 6] = 1.0                    # the host stalls for 1 s a few transfers in
        K.send_paced_write(ldr, pol, a, self.src[:n], pacer=None, clock=clk, log=self.log)
        self.assertTrue(self.stray(), "the mock should have parsed host data as a command")

    def test_host_stall_with_pacer_stops_before_the_loader_times_out(self):
        clk = FakeClock()
        self.dev.clock, self.dev.idle_budget_s = clk, 0.2
        clk.stall_at[40] = 1.0                           # a 1 s stall during the first block's data phase
        rc, res = self.run_restore(clock=clk, budget=200.0)
        self.assertEqual(rc, R.EXIT_STOPPED, self.text())
        self.assertEqual(self.stray(), [])               # nothing reached the command parser
        self.assertEqual(res["outcome"], "STOPPED")
        w = res["log"][0]["writes"][0]
        self.assertEqual(w["stopped"], "pacer")
        self.assertTrue(w["readback_equal"])             # the short receive wrote nothing
        self.assertEqual(self.dev.writes, [])
        self.assertEqual(self.dev.state, "reset")

    def test_card_that_differs_is_not_written(self):
        a, n = C.G8_TARGETS[0]
        changed = bytearray(self.src[:n])
        changed[100] ^= 1
        self.dev.seed(a, bytes(changed))
        rc, res = self.run_restore()
        self.assertEqual(rc, R.EXIT_CARD_DIFFERS, self.text())
        self.assertEqual(self.dev.writes, [])
        self.assertEqual(res["outcome"], "CARD_DIFFERS_FROM_BACKUP")
        self.assertEqual(self.dev.state, "reset")

    def test_corrupt_write_is_rewritten(self):
        self.dev.corrupt_writes = 1
        rc, res = self.run_restore(limit=3)
        self.assertEqual(rc, R.EXIT_OK, self.text())
        self.assertEqual(len(res["log"][0]["writes"]), 2)
        self.assertEqual(self.dev.storage(C.G8_REGION[0], 3 * C.G8_BLOCK), self.src[:3 * C.G8_BLOCK])

    def test_persistent_write_failure_stops(self):
        # (a silently DROPPED write of identical bytes cannot be seen in a rehearsal; persistence was proven in G6b)
        self.dev.corrupt_writes = 99
        rc, res = self.run_restore()
        self.assertEqual(rc, R.EXIT_STOPPED, self.text())
        self.assertEqual(res["blocks_done"], 0)
        self.assertEqual(len(res["log"][0]["writes"]), 1 + C.G8_MAX_REWRITES)
        self.assertEqual(self.dev.state, "reset")

    def test_policy_refusals(self):
        pol = R.RestoreWritePolicy(CODES, self.src, max_writes=5)
        a, n = C.G8_TARGETS[0]
        with self.assertRaises(W.ForbiddenOpcode):           # no 'is' sub=1 yet
            pol.precheck(a, self.src[:n])
        pol.storage_bound = True
        bad = bytearray(self.src[:n]); bad[0] ^= 1
        with self.assertRaises(W.ForbiddenOpcode):
            pol.precheck(a, bytes(bad))
        with self.assertRaises(W.ForbiddenOpcode):
            pol.precheck(ADDR, safe_block())                 # the G6 block is not a G8 target
        with self.assertRaises(W.ForbiddenOpcode):
            pol.check_command(K.encode_canary_write(a, n, C.G8_TARGETS))   # no precheck
        with self.assertRaises(W.ForbiddenOpcode):
            R.RestoreWritePolicy(CODES, self.src[:-1] + b"x", max_writes=1)
        with self.assertRaises(W.ForbiddenOpcode):
            K.encode_canary_write(a, n)                      # default allow-list is G6 only
        with self.assertRaises(W.ForbiddenOpcode):
            K.encode_canary_write(a, n, ((a, n),))           # ad-hoc allow-lists are refused

    def test_unpaced_write_refused(self):
        pol = R.RestoreWritePolicy(CODES, self.src, max_writes=1)
        with self.assertRaises(W.ForbiddenOpcode):
            K.send_paced_write(None, pol, *C.G8_TARGETS[0][:1], self.src[:C.G8_BLOCK], pacer=None)

    def test_real_needs_measurement_and_flag(self):
        a = argparse.Namespace(loader=self.loader_path, loader_patch="dt-emmc", source=self.source,
                               out=self.path("r2.json"), limit_blocks=None, max_retries=8, real=True,
                               i_have_user_approval_for_G8=True, wait=0.0, mock_loader_sha256=None,
                               mock_budget_ms=None)
        with um.patch.object(C, "G8_IDLE_BUDGET_MS", None):
            with self.assertRaises(safety.Refused):
                R.cmd_restore(a, log=self.log)
        with self.assertRaises(safety.Refused):
            safety.approve_g8(True, False)

    def test_wrong_source_refused(self):
        with open(self.source, "r+b") as f:
            f.seek(C.G8_REGION[0] + 10)
            f.write(b"\x00")
        with self.assertRaises(safety.Refused):
            self.run_restore()

    def test_g6_policy_cannot_reach_g8_blocks(self):
        pol = K.CanaryWritePolicy(CODES)
        g = W.OutboundGuard("loader", profile="g6", write_policy=pol)
        a, n = C.G8_TARGETS[0]
        with self.assertRaises(W.ForbiddenOpcode):
            g.check(K.WRITE_OPCODE + b"\0\0" + n.to_bytes(4, "little") + a.to_bytes(4, "little") + b"\0" * 4)


if __name__ == "__main__":
    unittest.main()
