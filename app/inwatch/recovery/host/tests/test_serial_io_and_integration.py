"""serial_io on a pseudo-terminal pair, and an in-process G3 simulation.

The pty comes from os.openpty() and is used by file descriptor only; no device
node is opened. The G3 simulation runs the real AdfuWaiter (real clock, fake
device source) in a thread and the real at_safe.send() with a fake port.
"""
from __future__ import annotations

import os
import select
import threading
import time
import unittest

from fakes import FAKE_PORT_PATH, FakePortFactory, TempDir, devs, synth

import adfu_wait
import at_safe
import serial_io


class TestPortPattern(unittest.TestCase):
    def test_port_regex(self):
        good = ["/dev/cu.usbmodem14201", "/dev/cu.usbmodemFAKE1", "/dev/cu.usbmodem1101"]
        bad = ["/dev/tty.usbmodem14201", "/dev/cu.Bluetooth-Incoming-Port", "/dev/cu.usbserial-1",
               "/dev/cu.usbmodem", "/dev/cu.usbmodem1/../../disk0", "/dev/disk2", "/dev/rdisk2",
               "/Volumes/x", "cu.usbmodem1", "/dev/cu.usbmodem1\n", "/dev/cu.usbmodem 1"]
        for p in good:
            self.assertTrue(serial_io.PORT_RE.match(p), p)
        for p in bad:
            self.assertFalse(serial_io.PORT_RE.match(p), p)

    def test_termios_port_refuses_bad_path_before_opening(self):
        for p in ("/dev/tty.usbmodem1", "/dev/disk0", None):
            with self.assertRaises(ValueError):
                serial_io.TermiosPort(path=p)


class TestTermiosPortOnPty(unittest.TestCase):
    def test_frame_goes_through_unchanged(self):
        master, slave = os.openpty()
        port = serial_io.TermiosPort(fd=slave)
        got = bytearray()

        def reader():  # drain the master side concurrently, as a real device would
            end = time.monotonic() + 3
            while len(got) < 17 and time.monotonic() < end:
                r, _, _ = select.select([master], [], [], 0.05)
                if r:
                    got.extend(os.read(master, 64))
        th = threading.Thread(target=reader)
        th.start()
        try:
            port.reset_input_buffer()
            at_safe.guarded_write(port, at_safe.encode("AT+WRX=always"))
            th.join(5)
            self.assertEqual(bytes(got), b"AT+WRX=always\x00d\x00a")  # raw mode: no CR/LF or NUL mangling
            os.write(master, b"OK\r\n")
            self.assertEqual(port.read(64, 1.0), b"OK\r\n")
            self.assertEqual(port.read(64, 0.05), b"")
        finally:
            port.close()
            os.close(master)


class TestFlushIsBounded(unittest.TestCase):
    """Review fix: tcdrain() held the GIL on Python 3.9, so the old helper-thread
    timeout could not fire and the pty test (and a stalled real peer) hung."""

    def test_flush_returns_when_nobody_reads(self):
        master, slave = os.openpty()
        port = serial_io.TermiosPort(fd=slave)
        try:
            port.write(at_safe.encode("AT+WRX=always"))  # direct write: test of the port object only
            t0 = time.monotonic()
            port.flush(timeout_s=0.3)
            self.assertLess(time.monotonic() - t0, 2.0)
        finally:
            port.close()
            os.close(master)

    def test_no_tcdrain_in_source(self):
        import ast
        tree = ast.parse(open(serial_io.__file__, encoding="utf-8").read())
        calls = [n.func.attr for n in ast.walk(tree)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)]
        self.assertNotIn("tcdrain", calls)


class TestG3Simulation(unittest.TestCase):
    """Waiter armed -> at_safe sends adfu -> device goes CDC -> gone -> ADFU -> gone -> CDC."""

    def test_roundtrip(self):
        t_sent = {}

        def on_write(data):
            t_sent["t"] = time.monotonic()

        def source():
            t = t_sent.get("t")
            if t is None:
                return devs(synth.HUB, synth.CDC)
            dt = time.monotonic() - t
            if dt < 0.05:
                return devs(synth.HUB)
            if dt < 0.35:
                return devs(synth.HUB, synth.ADFU)
            if dt < 0.45:
                return devs(synth.HUB)
            return devs(synth.HUB, synth.CDC)

        with TempDir() as d:
            log = d / "g3.json"
            # source_name "ioreg" so the real-mode gate accepts it: this test
            # simulates the real setup with a fake device list.
            w = adfu_wait.AdfuWaiter(source, source_name="ioreg", timeout_s=30, interval_s=0.005,
                                     linger_s=0.1, state_dir=d, log_path=log, out=lambda s: None)
            result = {}
            th = threading.Thread(target=lambda: result.update(w.run()))
            th.start()
            try:
                end = time.monotonic() + 5
                while time.monotonic() < end:
                    ok, _ = adfu_wait.check_waiter(d, require_real_source=True)
                    if ok:
                        break
                    time.sleep(0.01)
                self.assertTrue(ok, "waiter never armed")
                fac = FakePortFactory(on_write=on_write, read_raises=True)
                at_safe.send("AT+WRX=adfu", real=True, state_dir=d, g3_approved=True, source=source,
                             port_factory=fac, port_lister=lambda: [FAKE_PORT_PATH], out=lambda s: None)
                # a second adfu must now be refused: the waiter has seen ADFU or is not armed
                time.sleep(0.15)
                with self.assertRaises(at_safe.Refused):
                    at_safe.send("AT+WRX=adfu", real=True, state_dir=d, g3_approved=True,
                                 source=source, port_factory=fac, port_lister=lambda: [FAKE_PORT_PATH],
                                 out=lambda s: None)
            finally:
                th.join(10)
            self.assertFalse(th.is_alive())
            self.assertEqual(fac.all_writes, [b"AT+WRX=adfu\x00d\x00a"])
            self.assertEqual(result["outcome"], "roundtrip_ok", result)
            self.assertTrue(result["entered_adfu"] and result["adfu_exit_seen"] and result["normal_boot_back"])
            self.assertGreater(result["adfu_visible_duration_s"], 0.2)
            self.assertFalse(adfu_wait.lock_is_held(d))


if __name__ == "__main__":
    unittest.main()
