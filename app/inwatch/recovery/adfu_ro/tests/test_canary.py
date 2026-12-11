"""Step G6 write-path canary: mock only. One fixed block, the SAME bytes, witnessed before and after, af always."""
import argparse
import json
import os
import random
import struct
import sys
import unittest

from .helpers import TempDirCase, device
from .. import canary as K
from .. import cli
from .. import constants as C
from .. import safety
from .. import transport as T
from .. import wire as W
from ..fakeimage import build_fake_loader
from ..mock import MockTransport

TABLE = [b"gf", b"ri", b"rm", b"wm", b"is", b"ic", b"si", b"rc", b"rs", b"ws", b"es", b"cf", b"rr", b"sf", b"rx",
         b"af"]                                              # the loader's dispatch table 0x2ff70c44 (PROVEN order)
ADDR, LEN = C.G6_TARGET


def loader_with_table():
    b = bytearray(build_fake_loader())
    b[C.LOADER_DISPATCH_TABLE_OFF:C.LOADER_DISPATCH_TABLE_OFF + 32] = b"".join(TABLE)
    return bytes(b)


def safe_block(seed=11):
    rnd = random.Random(seed)
    blk = bytearray(rnd.randbytes(LEN))
    for o in K.command_hazards(blk, frozenset(TABLE)):
        blk[o] = 0xFF
    return bytes(blk)


class RecTransport(MockTransport):
    """Records every byte string that actually reached the mock; on_write(data) runs before it is delivered."""

    def __init__(self, dev, policy, on_write=None):
        MockTransport.__init__(self, dev, profile="g6", write_policy=policy)
        self.sent = []
        self.on_write = on_write

    def _write(self, data, timeout_ms=5000):
        if self.on_write:
            self.on_write(data)
        self.sent.append(bytes(data))
        MockTransport._write(self, data, timeout_ms)

    def write_commands(self):
        return [p for p in self.sent if len(p) == 16 and p[:2] == K.WRITE_OPCODE]


class CanaryCase(TempDirCase):
    def setUp(self):
        TempDirCase.setUp(self)
        self.loader_blob = loader_with_table()
        with open(self.loader_path, "wb") as f:
            f.write(self.loader_blob)
        import hashlib
        self.loader_sha = hashlib.sha256(self.loader_blob).hexdigest()
        self.dev = device()
        self.block = safe_block()
        self.dev.seed(ADDR, self.block)
        self.t = None
        self.sleeps = []

    def args(self, out=None, **kw):
        a = dict(loader=self.loader_path, loader_patch="dt-emmc", out=out or self.path("canary.bin"), real=False,
                 i_have_user_approval_for_G6=False, wait=0.0, max_retries=8, mock_loader_sha256=self.loader_sha)
        a.update(kw)
        return argparse.Namespace(**a)

    def run_canary(self, out=None, on_write=None, **kw):
        lines = []

        def factory(policy):
            self.t = RecTransport(self.dev, policy, on_write)
            return self.t
        rc = cli.cmd_canary(self.args(out, **kw), log=lambda m: lines.append(str(m)), transport_factory=factory,
                            sleep=self.sleeps.append)
        return rc, "\n".join(lines)

    def loader_ops(self):
        return [r["op"] for r in self.dev.log if r["stage"] == "loader" and r["op"] != "connect"]


class TestCanarySession(CanaryCase):
    def test_happy_path_same_bytes_verified_then_af(self):
        out = self.path("canary.bin")
        seen = {}

        def on_write(data):                   # the original + manifest must exist BEFORE the write command
            if len(data) == 16 and data[:2] == K.WRITE_OPCODE and "files" not in seen:
                seen["files"] = (os.path.exists(out), os.path.exists(out + ".manifest.json"))
        rc, text = self.run_canary(out, on_write)
        self.assertEqual(rc, K.EXIT_OK, text)
        self.assertEqual(seen["files"], (True, True))
        self.assertEqual(len(self.dev.writes), 1)
        w = self.dev.writes[0]
        self.assertEqual((w["address"], w["length"], w["data"]), (ADDR, LEN, self.block))
        self.assertEqual(self.dev.storage(ADDR, LEN), self.block)
        self.assertEqual(self.dev.state, "reset")
        ops = self.loader_ops()
        self.assertEqual(ops[0], "is")
        self.assertEqual(ops[-1], "af")
        self.assertEqual(ops.count(K.WRITE_OPCODE.decode()), 1)
        self.assertNotIn("es", ops)
        # every rs stayed in the G6 read scope; the data phase went out in 64-byte transfers
        for r in self.dev.log:
            if r.get("op") == "rs":
                self.assertTrue(C.G6_READ_SCOPE[0] <= r["address"] and r["address"] + r["length"] <= C.G6_READ_SCOPE[1])
        i = self.t.sent.index(self.t.write_commands()[0])
        data = self.t.sent[i + 1:i + 1 + LEN // C.G6_WRITE_XFER]
        self.assertTrue(all(len(p) == C.G6_WRITE_XFER for p in data))
        self.assertEqual(b"".join(data), self.block)
        # files: mode 600, original bytes, manifest status, result
        with open(out, "rb") as f:
            self.assertEqual(f.read(), self.block)
        for p in (out, out + ".manifest.json", out + ".result.json"):
            self.assertEqual(os.stat(p).st_mode & 0o777, 0o600, p)
        with open(out + ".manifest.json") as f:
            self.assertEqual(json.load(f)["status"], "ORIGINAL_SAVED_BEFORE_WRITE")
        with open(out + ".result.json") as f:
            res = json.load(f)
        self.assertEqual((res["outcome"], res["write_count"], res["session_ended_with_af1"]), ("VERIFIED", 1, True))
        self.assertIn(C.G6_SETTLE_S, self.sleeps)

    def test_readback_mismatch_rewrites_then_reports_and_ends(self):
        self.dev.corrupt_writes = 3                       # every write stores a flipped byte
        rc, text = self.run_canary()
        self.assertEqual(rc, K.EXIT_WRITE_UNVERIFIED, text)
        self.assertEqual(len(self.dev.writes), 1 + C.G6_MAX_REWRITES)
        self.assertTrue(all(w["sha256"] == self.dev.writes[0]["sha256"] for w in self.dev.writes))   # same bytes
        self.assertEqual(self.dev.state, "reset")
        self.assertEqual(self.loader_ops()[-1], "af")
        self.assertIn("may NOT hold its original bytes", text)
        self.assertIn("Do NOT unplug", text)
        with open(self.path("canary.bin.result.json")) as f:
            self.assertEqual(json.load(f)["outcome"], "UNVERIFIED")

    def test_one_bad_write_is_repaired_by_a_rewrite(self):
        self.dev.corrupt_writes = 1
        rc, text = self.run_canary()
        self.assertEqual(rc, K.EXIT_OK, text)
        self.assertEqual(len(self.dev.writes), 2)
        self.assertEqual(self.dev.storage(ADDR, LEN), self.block)

    def test_stale_buffer_after_write_does_not_fake_success(self):
        """After a write the loader buffer holds exactly the written bytes; failing reads (busy card) return them.
        A plain double read would 'verify' a corrupted block; the witnessed read-back must not."""
        self.dev.corrupt_writes = 1
        self.dev.busy_reads_after_write = 2
        rc, text = self.run_canary()
        self.assertEqual(rc, K.EXIT_OK, text)
        self.assertEqual(len(self.dev.writes), 2, text)
        self.assertIn("differs from the original", text)
        self.assertEqual(self.dev.storage(ADDR, LEN), self.block)

    def test_failed_driver_write_with_intact_block(self):
        self.dev.fail_writes = 1                          # status still 0xAA; the block keeps its bytes
        rc, text = self.run_canary()
        self.assertEqual(rc, K.EXIT_OK, text)             # indistinguishable by design (same bytes): see notes
        self.assertEqual(self.dev.storage(ADDR, LEN), self.block)

    def test_short_receive_status3_no_rewrite(self):
        self.dev.short_receive_after = 0x1000
        rc, text = self.run_canary()
        self.assertEqual(rc, K.EXIT_WRITE_UNVERIFIED, text)
        self.assertEqual(self.dev.writes, [])
        self.assertEqual(len(self.t.write_commands()), 1)
        self.assertEqual(self.dev.storage(ADDR, LEN), self.block)
        with open(self.path("canary.bin.result.json")) as f:
            self.assertEqual(json.load(f)["outcome"], "WRITE_FAILED_BLOCK_INTACT")
        self.assertEqual(self.dev.state, "reset")

    def test_buggy_flow_sending_other_bytes_is_stopped_by_the_guard(self):
        """A flow bug that skips the precheck and sends different data: the guard stops the data phase before the
        first differing transfer, the loader times out (status 3, nothing written) and the session still ends."""
        from unittest import mock

        def buggy(loader, policy, address, data, log=print):
            bad = bytearray(data)
            bad[0x1000] ^= 0x01
            loader.t.write(K.encode_canary_write(address, len(bad)))
            for off in range(0, len(bad), C.G6_WRITE_XFER):
                loader.t.write(bytes(bad[off:off + C.G6_WRITE_XFER]))
            return None
        with mock.patch.object(K, "send_canary_write", buggy):
            rc, text = self.run_canary()
        self.assertEqual(rc, K.EXIT_NOT_WRITTEN, text)
        self.assertEqual(self.dev.writes, [])
        sent = self.t.sent
        i = sent.index(self.t.write_commands()[0])
        self.assertEqual(b"".join(p for p in sent[i + 1:i + 1 + 0x1000 // 64]), self.block[:0x1000])
        bad_chunk = bytes([self.block[0x1000] ^ 0x01]) + self.block[0x1001:0x1040]
        self.assertNotIn(bad_chunk, sent)                 # the differing transfer never left the host
        self.assertEqual(len(sent[i + 1:]) - len([p for p in sent[i + 1:] if len(p) != 64]), 0x1000 // 64)
        self.assertIn("write-receive-timeout", [r["op"] for r in self.dev.log])
        self.assertEqual(self.dev.storage(ADDR, LEN), self.block)
        self.assertEqual(self.dev.state, "reset")
        self.assertIn("G6 STOPPED", text)

    def test_transfer_error_mid_data_still_ends_with_af(self):
        state = {"n": 0}

        def on_write(data):
            if len(data) == C.G6_WRITE_XFER:
                state["n"] += 1
                if state["n"] == 10:
                    raise T.TransportTimeout("injected bulk OUT timeout")
        rc, text = self.run_canary(on_write=on_write)
        self.assertEqual(rc, K.EXIT_WRITE_UNVERIFIED, text)
        self.assertEqual(self.dev.writes, [])
        self.assertIn("data phase interrupted", text)
        self.assertEqual(self.loader_ops()[-1], "af")
        self.assertEqual(self.dev.state, "reset")
        with open(self.path("canary.bin.result.json")) as f:
            self.assertEqual(json.load(f)["outcome"], "WRITE_FAILED_BLOCK_INTACT")

    def test_unwitnessed_original_is_never_written(self):
        self.dev.fail_reads[ADDR] = 1000                  # every target read fails: stale buffer only
        rc, text = self.run_canary()
        self.assertEqual(rc, K.EXIT_NOT_WRITTEN, text)
        self.assertEqual(self.t.write_commands(), [])
        self.assertEqual(self.dev.writes, [])
        self.assertFalse(os.path.exists(self.path("canary.bin")))
        self.assertEqual(self.dev.state, "reset")

    def test_command_code_in_payload_refused_before_write(self):
        blk = bytearray(self.block)
        blk[0x200:0x202] = b"es"                          # a 16-aligned slot starting with a loader command code
        self.dev.seed(ADDR, bytes(blk))
        rc, text = self.run_canary()
        self.assertEqual(rc, K.EXIT_NOT_WRITTEN, text)
        self.assertEqual(self.t.write_commands(), [])
        self.assertTrue(os.path.exists(self.path("canary.bin")))          # original kept for inspection
        self.assertIn("loader command code", text)
        self.assertEqual(self.dev.state, "reset")

    def test_is_failure_no_read_no_write(self):
        self.dev.is_init_fails = True
        rc, text = self.run_canary()
        self.assertEqual(rc, K.EXIT_NOT_WRITTEN, text)
        self.assertEqual(self.loader_ops(), ["is", "af"])

    def test_existing_output_refused(self):
        out = self.path("x.bin")
        open(out + ".result.json", "w").close()
        with self.assertRaises(safety.Refused):
            self.run_canary(out)
        self.assertEqual(self.dev.log, [])


class TestCanaryGuard(unittest.TestCase):
    def setUp(self):
        self.block = safe_block()
        self.policy = K.CanaryWritePolicy(frozenset(TABLE))

    def armed_guard(self):
        g = W.OutboundGuard("loader", profile="g6", write_policy=self.policy)
        g.check(W.encode_loader(b"is", sub=1))
        for _ in range(2):
            g.check(W.encode_loader(b"rs", length=LEN, address=ADDR))
            self.policy.observe_reply(ADDR, LEN, self.block)
        self.policy.set_reference(ADDR, self.block)
        return g

    def test_payload_mismatch_refused(self):
        g = self.armed_guard()
        bad = bytearray(self.block)
        bad[100] ^= 1
        with self.assertRaises(W.ForbiddenOpcode):
            self.policy.precheck(ADDR, bytes(bad))
        g.check(K.encode_canary_write(ADDR, LEN))
        g.check(self.block[:64])
        with self.assertRaises(W.ForbiddenOpcode):
            g.check(bytes(bad[64:128]))
        # the data phase is abandoned: the next write is checked as a command again (af passes, data does not)
        g.check(W.encode_loader(b"af", sub=1))
        with self.assertRaises(W.ForbiddenOpcode):
            g.check(self.block[128:192])

    def test_wrong_size_transfer_refused(self):
        g = self.armed_guard()
        g.check(K.encode_canary_write(ADDR, LEN))
        with self.assertRaises(W.ForbiddenOpcode):
            g.check(self.block[:512])

    def test_wrong_address_length_sub_refused(self):
        g = self.armed_guard()
        for a, n in ((ADDR + 0x4000, LEN), (ADDR - 0x200, LEN), (ADDR, 0x2000), (0x10000, LEN), (0, LEN)):
            with self.assertRaises(W.ForbiddenOpcode):
                K.encode_canary_write(a, n)
            with self.assertRaises(W.ForbiddenOpcode):
                g.check(K.WRITE_OPCODE + struct.pack("<HIII", 0, n, a, 0))
        for sub, extra in ((1, 0), (0, 1)):
            with self.assertRaises(W.ForbiddenOpcode):
                g.check(K.WRITE_OPCODE + struct.pack("<HIII", sub, LEN, ADDR, extra))
        # the erase command stays forbidden even with the allow-listed address
        for op in (b"es", b"wm", b"si", b"cf"):
            with self.assertRaises(W.ForbiddenOpcode):
                g.check(op + struct.pack("<HIII", 0, LEN, ADDR, 0))
        g.check(K.encode_canary_write(ADDR, LEN))          # the one valid command still passes afterwards

    def test_no_write_without_reference(self):
        g = W.OutboundGuard("loader", profile="g6", write_policy=self.policy)
        with self.assertRaises(W.ForbiddenOpcode):
            g.check(K.encode_canary_write(ADDR, LEN))

    def test_reference_needs_is_and_two_identical_reads(self):
        p = K.CanaryWritePolicy(frozenset(TABLE))
        with self.assertRaises(W.ForbiddenOpcode):
            p.set_reference(ADDR, self.block)                    # no is, no reads
        p.observe_command(b"is", 1, 0, 0)
        p.observe_reply(ADDR, LEN, self.block)
        with self.assertRaises(W.ForbiddenOpcode):
            p.set_reference(ADDR, self.block)                    # one read only
        other = bytes(LEN)
        p.observe_reply(ADDR, LEN, other)
        with self.assertRaises(W.ForbiddenOpcode):
            p.set_reference(ADDR, self.block)                    # second read differs
        p.observe_reply(ADDR + 0x4000, LEN, self.block)
        with self.assertRaises(W.ForbiddenOpcode):
            p.set_reference(ADDR, self.block)                    # a read of another block does not count
        p.observe_reply(ADDR, LEN, self.block)
        p.set_reference(ADDR, self.block)
        with self.assertRaises(W.ForbiddenOpcode):
            p.set_reference(ADDR, self.block)                    # once per session

    def test_write_budget(self):
        g = self.armed_guard()
        for _ in range(1 + C.G6_MAX_REWRITES):
            g.check(K.encode_canary_write(ADDR, LEN))
            for o in range(0, LEN, 64):
                g.check(self.block[o:o + 64])
        with self.assertRaises(W.ForbiddenOpcode):
            g.check(K.encode_canary_write(ADDR, LEN))

    def test_g6_reads_confined(self):
        g = W.OutboundGuard("loader", profile="g6", write_policy=self.policy)
        g.check(W.encode_loader(b"rs", length=0x4000, address=0x8000))
        with self.assertRaises(W.ForbiddenOpcode):
            g.check(W.encode_loader(b"rs", length=0x4000, address=C.FAT_WINDOW_START))

    def test_g4_g5_and_g3_guards_refuse_the_write(self):
        pkt = K.encode_canary_write(ADDR, LEN)
        for g in (W.OutboundGuard("loader"), W.OutboundGuard("loader", allow_storage=False)):
            with self.assertRaises(W.ForbiddenOpcode):
                g.check(pkt)
        t = MockTransport(device())                              # default (G4/G5-style) mock transport
        t.guard.stage = "loader"
        with self.assertRaises(W.ForbiddenOpcode):
            t.write(pkt)
        with self.assertRaises(ValueError):
            W.OutboundGuard("loader", write_policy=self.policy)  # a write policy only in profile g6
        with self.assertRaises(ValueError):
            W.OutboundGuard("loader", profile="g6")              # g6 needs one

    def test_usbtransport_policy_only_for_g6(self):
        for step in ("G4", "G5", "G3"):
            with self.assertRaises(PermissionError):
                T.UsbTransport(T._make_approval(step), write_policy=self.policy)
        with self.assertRaises(PermissionError):
            T.UsbTransport(T._make_approval("G6"))
        self.assertNotIn("usb", sys.modules)

    def test_hazard_scan(self):
        codes = frozenset(TABLE)
        self.assertEqual(K.command_hazards(b"\xff" * 64, codes), [])
        self.assertEqual(K.command_hazards(b"\0" * 16 + b"rs" + b"\0" * 46, codes), [16])
        self.assertEqual(K.command_hazards(b"\0" + b"rs" + b"\0" * 61, codes), [])   # not 16-aligned
        with self.assertRaises(safety.Refused):
            K.dispatcher_codes(build_fake_loader())                                  # no table: refused


class TestCanaryCli(CanaryCase):
    def cli(self, extra):
        return self.run_cli(["canary", "--loader", self.loader_path, "--out", self.path("c.bin")] + extra)

    def test_mock_cli_run(self):
        rc, text = self.cli(["--loader-patch", "dt-emmc", "--mock-loader-sha256", self.loader_sha])
        self.assertEqual(rc, K.EXIT_OK, text)
        self.assertIn("write path OK", text)

    def test_flags_required(self):
        cases = (
            [],                                                                  # no --loader-patch
            ["--loader-patch", "dt-emmc", "--real"],                             # no approval flag
            ["--loader-patch", "dt-emmc", "--i-have-user-approval-for-G6", "--mock-loader-sha256", self.loader_sha],
            ["--loader-patch", "dt-emmc", "--real", "--i-have-user-approval-for-G6",
             "--mock-loader-sha256", self.loader_sha],                           # mock options with --real
            ["--loader-patch", "dt-emmc", "--real", "--i-have-user-approval-for-G6"],   # test loader, real hash
        )
        for extra in cases:
            rc, text = self.cli(extra)
            self.assertEqual(rc, cli.EXIT_REFUSED, (extra, text))
            self.assertIn("REFUSED", text)
            self.assertFalse(os.path.exists(self.path("c.bin")))
        self.assertNotIn("usb", sys.modules)

    def test_no_address_options(self):
        for opt in ("--start", "--address", "--length", "--target"):
            with self.assertRaises(SystemExit):
                cli.build_parser().parse_args(["canary", "--loader", "x", "--out", "y", opt, "0x10000"])

    def test_g6_flag_unknown_to_dump(self):
        with self.assertRaises(SystemExit):
            cli.build_parser().parse_args(["dump", "--loader", "x", "--out", "y", "--i-have-user-approval-for-G6"])


class TestConstants(unittest.TestCase):
    def test_target_inside_runtimelog_and_aligned(self):
        rt = [p for p in C.DT_PARTITIONS if p[0] == "runtimel"][0]
        self.assertEqual(C.G6_TARGETS, ((0xD480000, 0x4000),))
        a, n = C.G6_TARGET
        self.assertTrue(rt[6] <= a and a + n <= rt[6] + rt[7])
        self.assertEqual(a % C.SECTOR, 0)
        self.assertEqual(n, C.RS_MAX)                             # one chunk: one driver write, one buffer fill
        self.assertEqual(n % C.G6_WRITE_XFER, 0)
        self.assertTrue(C.G6_READ_SCOPE[0] <= a and a + n <= C.G6_READ_SCOPE[1])


@unittest.skipUnless(os.environ.get("ADFU_RO_LOADER"), "set ADFU_RO_LOADER to the leopard adfus_u.bin")
class TestRealLoaderTable(CanaryCase):
    def test_dispatch_table_and_patched_mock_run(self):
        path = os.environ["ADFU_RO_LOADER"]
        blob = safety.check_loader(path)
        self.assertEqual([blob[C.LOADER_DISPATCH_TABLE_OFF + 2 * i:C.LOADER_DISPATCH_TABLE_OFF + 2 * i + 2]
                          for i in range(16)], TABLE)
        self.assertEqual(K.dispatcher_codes(safety.patch_loader(blob, "dt-emmc")), frozenset(TABLE))
        lines = []

        def factory(policy):
            self.t = RecTransport(self.dev, policy)
            return self.t
        args = self.args(loader=path, mock_loader_sha256=None)
        rc = cli.cmd_canary(args, log=lambda m: lines.append(str(m)), transport_factory=factory, sleep=lambda s: None)
        self.assertEqual(rc, K.EXIT_OK, "\n".join(lines))


if __name__ == "__main__":
    unittest.main()
