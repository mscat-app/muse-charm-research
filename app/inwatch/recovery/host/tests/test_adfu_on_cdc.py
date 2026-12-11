"""Tests for adfu_on_cdc.py with fake sources, fake ports and a fake waiter."""
from __future__ import annotations

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from fakes import (FAKE_PORT_PATH, FakePortFactory, FakeWaiter, ScriptedSource, TempDir, devs,
                   never_called, synth)

import adfu_on_cdc
import adfu_wait
import at_safe

FIX = Path(__file__).resolve().parent / "fixtures"
FRAME = b"AT+WRX=adfu\x00d\x00a"
NONE = devs(synth.HUB)
CDC = devs(synth.HUB, synth.CDC)
ADFU = devs(synth.HUB, synth.ADFU)


class ReactiveSource:
    """CDC appears/disappears like a crash loop; after a successful write it shows ADFU."""

    def __init__(self, cycle=((NONE, 10), (CDC, 5))):
        self.cycle = list(cycle)
        self.sent = False
        self.calls = 0
        self._seq = [x for x, n in self.cycle for _ in range(n)]

    def on_write(self, data):
        self.sent = True

    def __call__(self):
        self.calls += 1
        if self.sent:
            return ADFU
        return self._seq[(self.calls - 1) % len(self._seq)]


def run(d, **kw):
    msgs = []
    kw.setdefault("clock", adfu_wait.VirtualClock())
    kw.setdefault("timeout_s", 10)
    kw.setdefault("port_lister", lambda: [FAKE_PORT_PATH])
    rc = adfu_on_cdc.run(state_dir=d, out=msgs.append, **kw)
    return rc, msgs


class TestAdfuOnCdc(unittest.TestCase):
    def test_refused_without_flag(self):
        with TempDir() as d, FakeWaiter(d):
            for real in (False, True):
                rc, msgs = run(d, real=real, g3_approved=False, source=never_called,
                               port_factory=never_called)
                self.assertEqual(rc, adfu_on_cdc.EXIT_REFUSED)
                self.assertIn("--i-have-user-approval-for-G3", " ".join(msgs))

    def test_refused_without_waiter(self):
        with TempDir() as d:
            rc, _ = run(d, real=True, g3_approved=True, source=never_called, port_factory=never_called)
            self.assertEqual(rc, adfu_on_cdc.EXIT_REFUSED)

    def test_real_mode_refuses_fake_source_waiter(self):
        with TempDir() as d, FakeWaiter(d, source="fake"):
            rc, _ = run(d, real=True, g3_approved=True, source=never_called, port_factory=never_called)
            self.assertEqual(rc, adfu_on_cdc.EXIT_REFUSED)

    def test_dry_run_on_crashloop_fixture(self):
        from usb_ioreg import FakeIoregSequence
        with TempDir() as d, FakeWaiter(d, source="fake"):
            src = FakeIoregSequence.from_files([FIX / "crashloop.ioreg"])
            rc, msgs = run(d, real=False, g3_approved=True, source=src, port_factory=never_called)
            self.assertEqual(rc, 0)
            self.assertTrue(any("DRY RUN: would send" in m for m in msgs))
            self.assertEqual(src.calls, 31)  # first CDC snapshot is poll 31

    def test_real_send_on_first_appearance_then_adfu(self):
        with TempDir() as d, FakeWaiter(d):
            src = ReactiveSource()
            fac = FakePortFactory(on_write=src.on_write)
            rc, msgs = run(d, real=True, g3_approved=True, source=src, port_factory=fac)
            self.assertEqual(rc, adfu_on_cdc.EXIT_OK, msgs)
            self.assertEqual(fac.all_writes, [FRAME])
            self.assertEqual(fac.all_writes[0], at_safe.encode("AT+WRX=adfu"))
            self.assertTrue(all(p.closed for p in fac.ports))

    def test_open_fails_first_cycle_then_succeeds(self):
        with TempDir() as d, FakeWaiter(d):
            src = ReactiveSource()
            # port_wait 0.05 s at 10 ms retries -> 5 failed opens in the first window
            fac = FakePortFactory(fail_first=5, on_write=src.on_write)
            rc, msgs = run(d, real=True, g3_approved=True, source=src, port_factory=fac,
                           port_wait_s=0.05)
            self.assertEqual(rc, adfu_on_cdc.EXIT_OK, msgs)
            self.assertEqual(fac.all_writes, [FRAME])
            self.assertTrue(any("send attempt failed" in m for m in msgs))

    def test_all_attempts_fail(self):
        with TempDir() as d, FakeWaiter(d):
            src = ReactiveSource()
            fac = FakePortFactory(fail_first=10 ** 6)
            rc, _ = run(d, real=True, g3_approved=True, source=src, port_factory=fac,
                        port_wait_s=0.05, max_attempts=2)
            self.assertEqual(rc, adfu_on_cdc.EXIT_SEND_FAILED)
            self.assertEqual(fac.all_writes, [])

    def test_adfu_already_present(self):
        with TempDir() as d, FakeWaiter(d):
            rc, _ = run(d, real=True, g3_approved=True, source=lambda: ADFU, port_factory=never_called)
            self.assertEqual(rc, adfu_on_cdc.EXIT_ADFU_ALREADY)

    def test_timeout_without_cdc(self):
        with TempDir() as d, FakeWaiter(d):
            rc, _ = run(d, real=True, g3_approved=True, source=lambda: NONE, port_factory=never_called,
                        timeout_s=1)
            self.assertEqual(rc, adfu_on_cdc.EXIT_NO_CDC)

    def test_sent_but_no_adfu(self):
        with TempDir() as d, FakeWaiter(d):
            src = ScriptedSource([(NONE, 3), (CDC, 1), (NONE, 1)])
            fac = FakePortFactory()
            rc, _ = run(d, real=True, g3_approved=True, source=src, port_factory=fac, timeout_s=1)
            self.assertEqual(rc, adfu_on_cdc.EXIT_NO_ADFU_AFTER_SEND)
            self.assertEqual(fac.all_writes, [FRAME])

    def test_multiple_ports_refused(self):
        with TempDir() as d, FakeWaiter(d):
            src = ReactiveSource()
            rc, _ = run(d, real=True, g3_approved=True, source=src, port_factory=never_called,
                        port_lister=lambda: [FAKE_PORT_PATH, "/dev/cu.usbmodemFAKE2"])
            self.assertEqual(rc, adfu_on_cdc.EXIT_REFUSED)

    def test_bad_explicit_port_refused(self):
        with TempDir() as d, FakeWaiter(d):
            rc, _ = run(d, real=True, g3_approved=True, source=ReactiveSource(),
                        port_factory=never_called, port_path="/dev/tty.usbmodem1")
            self.assertEqual(rc, adfu_on_cdc.EXIT_REFUSED)

    def test_ambiguous_devices_not_sent(self):
        with TempDir() as d, FakeWaiter(d):
            rc, msgs = run(d, real=True, g3_approved=True,
                           source=lambda: devs(synth.CDC, synth.CDC), port_factory=never_called,
                           timeout_s=0.5)
            self.assertEqual(rc, adfu_on_cdc.EXIT_NO_CDC)
            self.assertTrue(any("ambiguous" in m for m in msgs))

    def test_require_transition_ignores_initial_cdc(self):
        with TempDir() as d, FakeWaiter(d):
            src = ScriptedSource([(CDC, 5), (NONE, 5), (CDC, 1)])
            fac = FakePortFactory()
            calls_at_send = []
            fac.port_kwargs["on_write"] = lambda b: calls_at_send.append(src.calls)
            rc, _ = run(d, real=True, g3_approved=True, source=src, port_factory=fac,
                        require_transition=True, timeout_s=0.5)
            self.assertEqual(fac.all_writes, [FRAME])
            self.assertEqual(calls_at_send, [11])

    def test_waiter_lost_between_cycles_stops_further_sends(self):
        with TempDir() as d:
            w = FakeWaiter(d)
            w.__enter__()
            state = {"n": 0}

            def on_write(b):
                state["n"] += 1
                w.heartbeat(state="adfu_present", adfu_seen=True)  # waiter no longer armed

            src = ReactiveSource()
            src.on_write = lambda b: None  # never shows ADFU, so CDC keeps cycling
            fac = FakePortFactory(on_write=on_write)
            try:
                rc, msgs = run(d, real=True, g3_approved=True, source=src, port_factory=fac)
            finally:
                w.__exit__(None, None, None)
            self.assertEqual(fac.all_writes, [FRAME])
            self.assertEqual(rc, adfu_on_cdc.EXIT_NO_ADFU_AFTER_SEND)

    def test_cli_fake_with_real_refused_and_dry_run(self):
        with TempDir() as d:
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(out):
                rc = adfu_on_cdc.main(["--real", "--i-have-user-approval-for-G3", "--state-dir", str(d),
                                       "--fake-ioreg", str(FIX / "crashloop.ioreg")])
            self.assertEqual(rc, adfu_on_cdc.EXIT_REFUSED)
            with redirect_stdout(out):
                rc = adfu_on_cdc.main(["--state-dir", str(d), "--fake-ioreg", str(FIX / "crashloop.ioreg")])
            self.assertEqual(rc, adfu_on_cdc.EXIT_REFUSED)  # no approval flag
            with FakeWaiter(d, source="fake"), redirect_stdout(out):
                rc = adfu_on_cdc.main(["--i-have-user-approval-for-G3", "--state-dir", str(d),
                                       "--fake-ioreg", str(FIX / "crashloop.ioreg")])
            self.assertEqual(rc, 0, out.getvalue())


class TestSendBounds(unittest.TestCase):
    """Review fixes: total sends are bounded, and a midway write error is never retried."""

    def test_total_sends_bounded_even_after_success(self):
        # The watch keeps coming back as CDC and never shows ADFU.
        src = ScriptedSource([(CDC, 3), (NONE, 3)] * 10)
        fac = FakePortFactory()
        with TempDir() as d, FakeWaiter(d):
            rc, msgs = run(d, real=True, g3_approved=True, source=src, port_factory=fac,
                           max_attempts=3, check=lambda sd, require_real_source: (True, "forced"))
        self.assertEqual(fac.all_writes, [FRAME] * 3)
        self.assertEqual(rc, adfu_on_cdc.EXIT_NO_ADFU_AFTER_SEND)
        self.assertTrue(any("not sending again" in m for m in msgs))

    def test_partial_write_is_not_retried(self):
        class PartialPort:
            def __init__(self, path):
                self.chunks = []

            def reset_input_buffer(self):
                pass

            def write(self, data):
                self.chunks.append(bytes(data[:5]))
                raise TimeoutError("serial write timed out after 5/15 bytes")

            def flush(self):
                pass

            def close(self):
                pass

        opened = []

        def factory(path):
            port = PartialPort(path)
            opened.append(port)
            return port

        src = ScriptedSource([(CDC, 3), (NONE, 3)] * 10)
        with TempDir() as d, FakeWaiter(d):
            rc, msgs = run(d, real=True, g3_approved=True, source=src, port_factory=factory,
                           port_wait_s=0.5, max_attempts=3,
                           check=lambda sd, require_real_source: (True, "forced"))
        self.assertEqual(len(opened), 1)
        self.assertEqual(sum(len(p.chunks) for p in opened), 1)
        self.assertEqual(rc, adfu_on_cdc.EXIT_SEND_FAILED)
        self.assertTrue(any("not retrying" in m for m in msgs))

    def test_open_failure_is_retried_within_bound(self):
        src = ScriptedSource([(NONE, 2), (CDC, 1000)])
        fac = FakePortFactory(fail_first=2)
        with TempDir() as d, FakeWaiter(d):
            rc, _ = run(d, real=True, g3_approved=True, source=src, port_factory=fac,
                        check=lambda sd, require_real_source: (True, "forced"))
        self.assertEqual(fac.all_writes, [FRAME])

    def test_cli_max_attempts_range(self):
        for bad in ("0", "11", "-1"):
            with self.subTest(v=bad), redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
                self.assertEqual(adfu_on_cdc.main(["--max-attempts", bad]), adfu_on_cdc.EXIT_REFUSED)


if __name__ == "__main__":
    unittest.main()
