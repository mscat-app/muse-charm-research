"""Tests for at_safe.py: allow-list exactness, encoder bytes, gates. Fakes only."""
from __future__ import annotations

import io
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from fakes import (FAKE_PORT_PATH, FakePortFactory, FakeWaiter, TempDir, devs, never_called,
                   synth)

import at_safe
import serial_io

CDC_ONLY = lambda: devs(synth.HUB, synth.CDC)  # noqa: E731

# Inputs that must all be refused. They are test inputs only; the point of the
# test is that none of them can ever reach a port.
NASTY = [
    "AT+WRX=nvram", "AT+WRX=nvram,", "AT+WRX=nvram,BT_MAC", "AT+WRX=nvram,,", "AT+WRX=nvram,BT_MAC,1",
    "AT+WRX=getNvram", "AT+WRX=adfu ", " AT+WRX=adfu", "AT+WRX=adfu,1", "AT+WRX=adfu,",
    "AT+WRX=adfu\n", "AT+WRX=adfu\r\n", "AT+WRX=adfu\r", "AT+WRX=adfu\x00", "AT+WRX=adfu\tx",
    "AT+WRX=adfu\x7f", "AT+WRX=adfu\\n", "at+wrx=adfu", "AT+WRX=ADFU", "AT+wrx=adfu", "AT+WRX=Adfu",
    "AT+WRX=partUpan", "AT+WRX=mergeUpan", "AT+WRX=mas", "AT+WRX=masss", "AT+WRX=mass,",
    "AT+WRX=mass ", "AT+WRX=massnvram", "AT+WRX=mass\x00nvram", "AT+WRX=always\nAT+WRX=nvram",
    "AT+WRX=always;AT+WRX=dump", "AT+WRX=always\r\nAT+WRX=partUpan", "AT+WRX=dump", "AT+WRX=jtag",
    "AT+WRX=testWrite", "AT+WRX=testReplaceData", "AT+WRX=delClock", "AT+WRX=clearInfo",
    "AT+WRX=ota", "AT+WRX=ramdump", "AT+WRX=coreDump", "AT+WRX=reboot", "AT+WRX=hideUpan",
    "AT+WRX=", "AT+WRX", "", " ", "adfu", "mass", "always", "WRX=adfu", "+WRX=adfu", "AT+WRX=adf",
    "AT+WRX==adfu", "AT+WRX=adfu=", "AT+WRX=realupan", "AT+WRX=REALUPAN", "AT+WRX=realUpan,",
    "AT+WRX=savemenu", "AT+WRX=saveMenu,", "AT+WRX=always,", "AT+WRX=always ,", "AT+WRX= always",
    "AT +WRX=always", "AT+WRX=saveMenu\x00\x64\x00\x61", "AT+WRX=always\x00d\x00a",
    "AT+WRX=adfuAT+WRX=adfu", "AT+WRX=adfu\x00AT+WRX=adfu", "AT+WRX=always" + "A" * 200,
    # Unicode lookalikes / invisible characters
    "AT+WRX=аdfu",            # Cyrillic a
    "AT+WRX=mаss",            # Cyrillic a
    "AT+WRX=ɑlways",          # Latin alpha
    "ＡＴ+WRX=adfu",       # fullwidth AT
    "AT＋WRX=adfu",            # fullwidth plus
    "AT+WRX＝adfu",            # fullwidth equals
    "AT+WRX=ｍａｓｓ",  # fullwidth mass
    "AT+WRX=adfu​",           # zero-width space
    "﻿AT+WRX=adfu",           # BOM
    "AT+WRX=ádfu",           # combining accent
    "AT+WRX=alwayſ",          # long s
    "AT+WRX=always ",         # no-break space
    "AT+WRX=saveMenu ",       # line separator
    "AT+WRX=reаlUpan",        # Cyrillic a
    "AT+WRX=adfu‮",           # RTL override
    "AT+WRX=ⓐdfu",            # circled a
    "AT+WRX=adfü",            # u umlaut
    "AT+WRX=mass，",           # fullwidth comma
    "AT+WRX=mass‚",           # low-9 quote (comma lookalike)
]


class StrSubclass(str):
    def __eq__(self, other):
        return True

    def __hash__(self):
        return hash("AT+WRX=always")


class TestAllowList(unittest.TestCase):
    def test_exact_allow_list(self):
        self.assertEqual(at_safe.ALLOWED, frozenset({
            "AT+WRX=always", "AT+WRX=mass", "AT+WRX=realUpan", "AT+WRX=saveMenu", "AT+WRX=adfu"}))
        self.assertIsInstance(at_safe.ALLOWED, frozenset)
        for c in at_safe.ALLOWED:
            self.assertEqual(at_safe.validate(c), c)

    def test_frame_table_is_read_only(self):
        with self.assertRaises(TypeError):
            at_safe.FRAMES["AT+WRX=x"] = b"x"  # type: ignore[index]

    def test_at_least_40_nasty_variants(self):
        self.assertGreaterEqual(len(NASTY), 40)
        self.assertEqual(len(set(NASTY)), len(NASTY))
        for s in NASTY:
            self.assertNotIn(s, at_safe.ALLOWED)

    def test_nasty_variants_refused_everywhere(self):
        with TempDir() as d, FakeWaiter(d):
            for s in NASTY:
                with self.subTest(s=s):
                    with self.assertRaises(at_safe.Refused):
                        at_safe.validate(s)
                    with self.assertRaises(at_safe.Refused):
                        at_safe.encode(s)
                    fac = FakePortFactory()
                    with self.assertRaises(at_safe.Refused):
                        at_safe.send(s, real=True, state_dir=d, g3_approved=True, source=CDC_ONLY,
                                     port_factory=fac, port_lister=lambda: [FAKE_PORT_PATH],
                                     out=lambda m: None)
                    self.assertEqual(fac.opened, [])

    def test_non_str_types_refused(self):
        for v in (b"AT+WRX=always", bytearray(b"AT+WRX=always"), None, 1, ["AT+WRX=always"],
                  StrSubclass("AT+WRX=nvram"), memoryview(b"AT+WRX=mass")):
            with self.subTest(v=v):
                with self.assertRaises(at_safe.Refused):
                    at_safe.encode(v)

    def test_encoder_bytes(self):
        expect = {
            "AT+WRX=always": b"AT+WRX=always\x00d\x00a",
            "AT+WRX=mass": b"AT+WRX=mass\x00d\x00a",
            "AT+WRX=realUpan": b"AT+WRX=realUpan\x00d\x00a",
            "AT+WRX=saveMenu": b"AT+WRX=saveMenu\x00d\x00a",
            "AT+WRX=adfu": b"AT+WRX=adfu\x00d\x00a",
        }
        for c, b in expect.items():
            self.assertEqual(at_safe.encode(c), b)
            self.assertEqual(at_safe.encode(c)[-4:], bytes([0x00, 0x64, 0x00, 0x61]))
        self.assertEqual(at_safe.encode("AT+WRX=adfu").hex(" "),
                         "41 54 2b 57 52 58 3d 61 64 66 75 00 64 00 61")

    def test_frames_contain_no_forbidden_words(self):
        bad = ("partupan", "mergeupan", "nvram", "dump", "jtag", "testwrite", "testreplacedata",
               "delclock", "clearinfo", "ota", "ramdump", ",")
        for f in at_safe.FRAMES.values():
            low = f.decode("latin-1").lower()
            for w in bad:
                self.assertNotIn(w, low)

    def test_firmware_prefix_dispatch_resolves_to_intended_entry(self):
        # The 34-entry firmware AT table in order (PLAN 0.3, otapath notes). The
        # firmware picks the FIRST entry e with strncmp(input, e, strlen(e)) == 0.
        table = ["dump", "showlog", "hidelog", "always", "realUpan", "hideUpan", "partUpan",
                 "mergeUpan", "mass", "reboot", "adfu", "jtag", "volAdj", "mic", "voice", "clockTest",
                 "imgTest", "sleepData", "saveBat", "coreDump", "nvram", "light", "getNvram", "gcid",
                 "setYZLAuth", "screenShot", "keyScreenShot", "clearBindTime", "clearInfo",
                 "setLocation", "gpsCWTest", "gpsGetCNR", "gpsGetSNR", "saveMenu"]
        self.assertEqual(len(table), 34)
        self.assertEqual(table.index("adfu"), 10)
        self.assertEqual(table.index("nvram"), 20)
        for c in at_safe.ALLOWED:
            arg = c[len("AT+WRX="):]
            first = next(e for e in table if arg.startswith(e))
            self.assertEqual(first, arg, "%s would dispatch to %s" % (c, first))
            # and the frame body (up to the NUL) is exactly the entry: no argument bytes
            body = at_safe.encode(c).split(b"\x00")[0]
            self.assertEqual(body, ("AT+WRX=" + first).encode())
        # Why exact match matters: these would all hit a destructive entry by prefix.
        for s in ("massX", "nvram,", "nvramBT", "partUpanX", "dumpling"):
            first = next((e for e in table if s.startswith(e)), None)
            self.assertIsNotNone(first)
            self.assertNotIn("AT+WRX=" + s, at_safe.ALLOWED)

    def test_guarded_write_rejects_anything_not_precomputed(self):
        fac = FakePortFactory()
        port = fac(FAKE_PORT_PATH)
        for frame in (b"AT+WRX=nvram\x00d\x00a", b"AT+WRX=adfu", bytearray(at_safe.FRAMES["AT+WRX=mass"]),
                      at_safe.FRAMES["AT+WRX=mass"] + b"\x00", b"", "AT+WRX=mass"):
            with self.subTest(frame=frame):
                with self.assertRaises(at_safe.Refused):
                    at_safe.guarded_write(port, frame)
        self.assertEqual(port.writes, [])


class TestG3Gate(unittest.TestCase):
    def _send_adfu(self, d, real, approved=True, **kw):
        fac = FakePortFactory()
        kw.setdefault("source", CDC_ONLY)
        at_safe.send("AT+WRX=adfu", real=real, state_dir=d, g3_approved=approved,
                     port_factory=fac, port_lister=lambda: [FAKE_PORT_PATH], wait_s=0.05,
                     out=lambda m: None, **kw)
        return fac

    def assertRefused(self, d, real, approved=True, pattern=None):
        with self.assertRaises(at_safe.Refused) as cm:
            self._send_adfu(d, real, approved)
        if pattern:
            self.assertIn(pattern, str(cm.exception))

    def test_no_flag_refused_dry_and_real(self):
        with TempDir() as d, FakeWaiter(d):
            for real in (False, True):
                self.assertRefused(d, real, approved=False, pattern="--i-have-user-approval-for-G3")

    def test_flag_but_no_waiter(self):
        with TempDir() as d:
            for real in (False, True):
                self.assertRefused(d, real, pattern="lock")

    def test_heartbeat_without_lock(self):
        with TempDir() as d, FakeWaiter(d, hold_lock=False):
            self.assertRefused(d, True, pattern="lock")

    def test_lock_without_heartbeat(self):
        with TempDir() as d, FakeWaiter(d, write_heartbeat=False):
            self.assertRefused(d, True, pattern="heartbeat")

    def test_stale_heartbeat(self):
        with TempDir() as d, FakeWaiter(d, heartbeat_wall=time.time() - 10):
            self.assertRefused(d, True, pattern="stale")

    def test_future_heartbeat(self):
        with TempDir() as d, FakeWaiter(d, heartbeat_wall=time.time() + 30):
            self.assertRefused(d, True, pattern="stale")

    def test_not_armed_states(self):
        for state in ("starting", "degraded", "adfu_present", "adfu_gone", "app_back", "done"):
            with self.subTest(state=state), TempDir() as d, FakeWaiter(d, state=state):
                self.assertRefused(d, True, pattern="not 'armed'")

    def test_adfu_already_seen(self):
        with TempDir() as d, FakeWaiter(d, adfu_seen=True):
            self.assertRefused(d, True, pattern="already seen")

    def test_too_little_time_left(self):
        with TempDir() as d, FakeWaiter(d, deadline_wall=time.time() + 5):
            self.assertRefused(d, True, pattern="left")

    def test_virtual_clock_waiter_refused(self):
        with TempDir() as d, FakeWaiter(d, virtual_clock=True):
            self.assertRefused(d, False, pattern="virtual")

    def test_dead_pid(self):
        with TempDir() as d, FakeWaiter(d, pid=2 ** 22 + 12345):
            self.assertRefused(d, True, pattern="not alive")

    def test_non_finite_or_odd_heartbeat_numbers(self):
        # Review fix: float("nan") made the age check pass (nan > 2.0 is False).
        for field in ("heartbeat_wall", "deadline_wall"):
            for bad in (float("nan"), float("inf"), float("-inf"), "nan", "1e12", True, None, {"x": 1}, [1]):
                with self.subTest(field=field, value=bad), TempDir() as d, FakeWaiter(d, **{field: bad}):
                    self.assertRefused(d, True, pattern="finite")

    def test_heartbeat_pid_must_be_lock_holder(self):
        # Review fix: a live but unrelated pid (here 1) in the heartbeat was accepted.
        with TempDir() as d, FakeWaiter(d, pid=1):
            self.assertRefused(d, True, pattern="not the lock holder")

    def test_missing_flags_count_as_unsafe(self):
        for field in ("virtual_clock", "adfu_seen"):
            with self.subTest(field=field), TempDir() as d, FakeWaiter(d, **{field: None}):
                self.assertRefused(d, True)

    def test_fake_source_waiter_ok_for_dry_run_only(self):
        with TempDir() as d, FakeWaiter(d, source="fake"):
            fac = self._send_adfu(d, real=False)
            self.assertEqual(fac.opened, [])
            self.assertRefused(d, True, pattern="not the real ioreg")

    def test_armed_waiter_real_send_writes_exactly_one_frame(self):
        with TempDir() as d, FakeWaiter(d):
            fac = self._send_adfu(d, real=True)
            self.assertEqual(fac.opened, [FAKE_PORT_PATH])
            self.assertEqual(fac.all_writes, [b"AT+WRX=adfu\x00d\x00a"])
            self.assertTrue(fac.ports[0].closed)

    def test_armed_waiter_dry_run_opens_nothing(self):
        with TempDir() as d, FakeWaiter(d):
            fac = self._send_adfu(d, real=False, source=never_called)
            self.assertEqual(fac.opened, [])

    def test_adfu_port_vanishing_on_read_is_handled(self):
        with TempDir() as d, FakeWaiter(d):
            fac = FakePortFactory(read_raises=True)
            msgs = []
            at_safe.send("AT+WRX=adfu", real=True, state_dir=d, g3_approved=True, source=CDC_ONLY,
                         port_factory=fac, port_lister=lambda: [FAKE_PORT_PATH], out=msgs.append)
            self.assertEqual(fac.all_writes, [at_safe.FRAMES["AT+WRX=adfu"]])
            self.assertTrue(any("port closed" in m for m in msgs))

    def test_flag_irrelevant_for_other_commands(self):
        with TempDir() as d:  # no waiter at all
            fac = FakePortFactory()
            at_safe.send("AT+WRX=always", real=True, state_dir=d, source=CDC_ONLY, port_factory=fac,
                         port_lister=lambda: [FAKE_PORT_PATH], wait_s=0.05, out=lambda m: None)
            self.assertEqual(fac.all_writes, [b"AT+WRX=always\x00d\x00a"])


class TestRealPathPreflight(unittest.TestCase):
    def _send(self, source, lister=lambda: [FAKE_PORT_PATH], port=None):
        fac = FakePortFactory()
        with TempDir() as d:
            try:
                at_safe.send("AT+WRX=mass", real=True, state_dir=d, source=source, port_factory=fac,
                             port_lister=lister, port_path=port, wait_s=0.05, out=lambda m: None)
            finally:
                self.opened = fac.opened
        return fac

    def test_needs_exactly_one_cdc(self):
        cases = {
            "none": lambda: devs(synth.HUB),
            "two": lambda: devs(synth.CDC, synth.CDC),
            "msc": lambda: devs(synth.MSC),
            "cdc+msc": lambda: devs(synth.CDC, synth.MSC),
            "adfu": lambda: devs(synth.ADFU),
            "cdc+adfu": lambda: devs(synth.CDC, synth.ADFU),
            "ioreg failed": lambda: None,
        }
        for name, src in cases.items():
            with self.subTest(case=name):
                with self.assertRaises(at_safe.Refused):
                    self._send(src)
                self.assertEqual(self.opened, [])

    def test_port_resolution(self):
        for lister in (lambda: [], lambda: [FAKE_PORT_PATH, "/dev/cu.usbmodemFAKE2"]):
            with self.assertRaises(at_safe.Refused):
                self._send(CDC_ONLY, lister=lister)
            self.assertEqual(self.opened, [])
        for bad in ("/dev/tty.usbmodem1", "/dev/cu.Bluetooth-Incoming-Port", "/dev/cu.usbmodem1/../x",
                    "/tmp/x", "/dev/disk2", "/dev/cu.usbmodem 1", "/dev/cu.usbmodem1\n"):
            with self.subTest(port=bad):
                with self.assertRaises(at_safe.Refused):
                    self._send(CDC_ONLY, lister=lambda: [], port=bad)
                self.assertEqual(self.opened, [])
        fac = self._send(CDC_ONLY, lister=lambda: [], port="/dev/cu.usbmodem14201")
        self.assertEqual(fac.opened, ["/dev/cu.usbmodem14201"])
        self.assertEqual(fac.all_writes, [b"AT+WRX=mass\x00d\x00a"])


class TestCli(unittest.TestCase):
    def _main(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(at_safe, "IoregSource", never_called), \
                mock.patch.object(serial_io, "open_real_port", never_called), \
                mock.patch.object(serial_io, "list_cdc_ports", never_called), \
                redirect_stdout(out), redirect_stderr(err):
            try:
                rc = at_safe.main(argv)
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue() + err.getvalue()

    def test_list(self):
        rc, text = self._main(["--list"])
        self.assertEqual(rc, 0)
        self.assertIn("41 54 2b 57 52 58 3d 61 64 66 75 00 64 00 61", text)

    def test_dry_run_default(self):
        rc, text = self._main(["AT+WRX=always"])
        self.assertEqual(rc, 0)
        self.assertIn("DRY RUN", text)

    def test_refusals(self):
        with TempDir() as d:
            for argv in (["AT+WRX=nvram"], ["--real", "AT+WRX=nvram,"], ["AT+WRX=adfu ", "--real"],
                         ["AT+WRX=adfu"], ["AT+WRX=adfu", "--i-have-user-approval-for-G3", "--state-dir", str(d)],
                         ["--real", "AT+WRX=adfu", "--state-dir", str(d)], []):
                with self.subTest(argv=argv):
                    rc, text = self._main(argv)
                    self.assertEqual(rc, 2, text)
                    self.assertIn("refused", text)

    def test_no_option_abbreviation(self):
        with TempDir() as d:
            rc, _ = self._main(["AT+WRX=adfu", "--i-have", "--state-dir", str(d)])
            self.assertEqual(rc, 2)
            rc, _ = self._main(["AT+WRX=adfu", "--i-have-user-approval", "--state-dir", str(d)])
            self.assertEqual(rc, 2)

    def test_check_waiter(self):
        with TempDir() as d:
            rc, text = self._main(["--check-waiter", "--state-dir", str(d)])
            self.assertEqual(rc, 2)
            with FakeWaiter(d):
                rc, text = self._main(["--check-waiter", "--real", "--state-dir", str(d)])
                self.assertEqual(rc, 0, text)


if __name__ == "__main__":
    unittest.main()
