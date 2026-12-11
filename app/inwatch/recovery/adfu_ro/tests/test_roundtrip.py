"""G3 round trip: enter ROM ADFU, loader into RAM, handshake, 'af' sub=1. No storage command may leave."""
import argparse

from .helpers import TempDirCase, device
from .. import cli
from .. import safety
from .. import wire as W
from ..mock import MockTransport


class RecordingTransport(MockTransport):
    def __init__(self, dev, **kw):
        MockTransport.__init__(self, dev, **kw)
        self.sent = []

    def _write(self, data, timeout_ms=5000):
        self.sent.append(bytes(data))
        MockTransport._write(self, data, timeout_ms)


class RoundTripTest(TempDirCase):
    def _args(self, real=False, flag=False):
        return argparse.Namespace(loader=self.loader_path, real=real, i_have_user_approval_for_G3=flag,
                                  wait=0.0, mock_loader_sha256=self.loader_sha)

    def test_roundtrip_ends_with_af_and_reset(self):
        dev = device()
        t = RecordingTransport(dev, allow_storage=False)
        log = []
        rc = cli.cmd_roundtrip(self._args(), log=log.append, transport=t)
        self.assertEqual(rc, cli.EXIT_OK, "\n".join(map(str, log)))
        self.assertEqual(dev.state, "reset")
        loader_cmds = [W.decode_loader(p)[0] for p in t.sent if len(p) == 16 and p != W.CONNECT_REQUEST]
        self.assertEqual(loader_cmds, [b"af"])
        self.assertTrue(any("'af' sub=1 acknowledged" in str(m) for m in log))

    def test_guard_refuses_storage_commands_in_g3(self):
        g = W.OutboundGuard("loader", allow_storage=False)
        g.check(W.CONNECT_REQUEST)
        g.check(W.frame_ack(0))
        g.check(W.encode_loader(b"af", sub=1))
        for pkt in (W.encode_loader(b"is", sub=1), W.encode_loader(b"rs", length=0x200, address=0x10000)):
            with self.assertRaises(W.ForbiddenOpcode):
                g.check(pkt)

    def test_default_guard_still_allows_storage_reads(self):
        g = W.OutboundGuard("loader")
        g.check(W.encode_loader(b"is", sub=1))
        g.check(W.encode_loader(b"rs", length=0x200, address=0x10000))

    def test_real_needs_g3_flag(self):
        for real, flag in ((False, True), (True, False), (False, False)):
            with self.assertRaises(safety.Refused):
                safety.approve_g3(real, flag)

    def test_cli_roundtrip_without_real_is_refused(self):
        rc, out = self.run_cli(["roundtrip", "--loader", self.loader_path, "--mock-loader-sha256",
                                self.loader_sha])
        self.assertEqual(rc, cli.EXIT_REFUSED, out)

    def test_wrong_loader_is_refused_before_usb(self):
        bad = self.path("bad.bin")
        open(bad, "wb").write(b"x" * 100)
        rc, out = self.run_cli(["roundtrip", "--loader", bad, "--real", "--i-have-user-approval-for-G3"])
        self.assertEqual(rc, cli.EXIT_REFUSED, out)
        self.assertNotIn("10d6", out.split("REFUSED")[0] if "REFUSED" in out else "")
