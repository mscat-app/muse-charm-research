"""Tests for usb_ioreg.py and adfu_wait.py on synthesised ioreg text. No hardware."""
from __future__ import annotations

import json
import subprocess
import sys
import time
import unittest
from pathlib import Path

from fakes import HOST, FakeWaiter, ScriptedSource, TempDir, devs, synth

import adfu_wait
import usb_ioreg
from usb_ioreg import FakeIoregSequence, IoregSource, parse_fake_sequence, parse_ioreg

FIX = Path(__file__).resolve().parent / "fixtures"


class TestParseIoreg(unittest.TestCase):
    def test_devices_and_ids(self):
        text = synth.ioreg_text([synth.HUB, synth.KEYBOARD, synth.CDC, synth.OTHER_ACTIONS])
        d = parse_ioreg(text)
        self.assertEqual([x.key for x in d], ["05e3:0610", "05ac:029c", "10d6:b00a", "10d6:10d7"])
        cdc = d[2]
        self.assertTrue(cdc.is_cdc and cdc.is_app and not cdc.is_adfu)
        self.assertEqual(cdc.name, "USB-CDC")
        self.assertEqual(cdc.location_id, 0x00120000)
        self.assertEqual(usb_ioreg.summarize_actions(d), {"adfu": 0, "cdc": 1, "msc": 0, "other_actions": 1})

    def test_hex_ids_and_adfu(self):
        d = parse_ioreg(synth.ioreg_text([synth.ADFU], hex_ids=True))
        self.assertEqual(len(d), 1)
        self.assertTrue(d[0].is_adfu)

    def test_interface_nodes_not_counted(self):
        d = parse_ioreg(synth.ioreg_text([synth.ADFU, synth.ADFU_IFACE]))
        self.assertEqual(len(d), 1)

    def test_alt_adfu_pids(self):
        for pid in usb_ioreg.ADFU_ALT_PIDS:
            d = parse_ioreg(synth.ioreg_text([("X", "IOUSBHostDevice", 0x10D6, pid, 1)]))
            self.assertTrue(d[0].is_adfu)

    def test_garbage_and_empty(self):
        self.assertEqual(parse_ioreg(""), [])
        self.assertEqual(parse_ioreg("random\n\"idVendor\" = 4310\n"), [])  # no idProduct
        txt = '+-o X@1  <class IOUSBHostDevice, id 1>\n  "idVendor" = abc\n  "idProduct" = 4310\n'
        self.assertEqual(parse_ioreg(txt), [])
        txt = '+-o X@1  <class IOUSBHostDevice, id 1>\n  "idVendor" = 99999\n  "idProduct" = 4310\n'
        self.assertEqual(parse_ioreg(txt), [])

    def test_vendor_only_in_other_node(self):
        # idVendor in one node and idProduct in the next must not combine.
        txt = ('+-o A@1  <class IOUSBHostDevice, id 1>\n  "idVendor" = 4310\n'
               '+-o B@2  <class IOUSBHostDevice, id 2>\n  "idProduct" = 4310\n')
        self.assertEqual(parse_ioreg(txt), [])

    def test_fake_sequence_format(self):
        txt = "pre\n#--- x3\nA\n#---\n#--- fail x2\nignored\n#--- x0\nZ\n"
        items = parse_fake_sequence(txt)
        self.assertEqual(items, [("pre", 1), ("A", 3), ("", 1), (None, 2)])
        src = FakeIoregSequence(items)
        out = [src() for _ in range(9)]
        self.assertEqual([o is None for o in out], [False] * 5 + [True] * 4)  # last item repeats

    def test_ioreg_source_with_fake_runner(self):
        class R:
            def __init__(self, rc, out):
                self.returncode, self.stdout = rc, out

        text = synth.ioreg_text([synth.CDC])
        calls = []

        def runner(cmd, **kw):
            calls.append(cmd)
            return R(0, text)
        self.assertEqual([d.key for d in IoregSource(runner=runner)()], ["10d6:b00a"])
        self.assertEqual(calls, [["ioreg", "-p", "IOUSB", "-l", "-w0"]])
        self.assertIsNone(IoregSource(runner=lambda c, **k: R(1, ""))())

        def boom(c, **k):
            raise OSError("no ioreg")
        self.assertIsNone(IoregSource(runner=boom)())

        def slow(c, **k):
            raise subprocess.TimeoutExpired(c, 2)
        self.assertIsNone(IoregSource(runner=slow)())


def run_fixture(name, state_dir=None, log=None, timeout=40.0, **kw):
    src = FakeIoregSequence.from_files([FIX / (name + ".ioreg")])
    w = adfu_wait.AdfuWaiter(src, source_name="fake", timeout_s=timeout, interval_s=0.05,
                             state_dir=state_dir, log_path=log, clock=adfu_wait.VirtualClock(),
                             out=lambda s: None, **kw)
    return w, w.run()


class TestWaiterFixtures(unittest.TestCase):
    def test_success(self):
        w, s = run_fixture("g3_success")
        self.assertEqual(s["outcome"], "roundtrip_ok")
        self.assertEqual(s["exit_code"], 0)
        self.assertTrue(s["entered_adfu"] and s["adfu_exit_seen"] and s["normal_boot_back"])
        self.assertAlmostEqual(s["app_gone_before_adfu_s"], 1.0, places=2)
        self.assertAlmostEqual(s["adfu_first_seen_s"], 2.2, places=2)
        self.assertAlmostEqual(s["adfu_visible_duration_s"], 8.25, places=2)
        self.assertAlmostEqual(s["app_back_s"], 13.45, places=2)
        self.assertEqual(s["app_back_id"], "10d6:b00a")
        names = [e["event"] for e in w.events]
        self.assertEqual(names, ["initial", "app_disappeared", "adfu_appeared", "adfu_disappeared",
                                 "app_appeared"])
        self.assertLessEqual(s["max_poll_gap_s"], 0.051)

    def test_hang(self):
        _, s = run_fixture("g3_hang", timeout=20)
        self.assertEqual((s["outcome"], s["exit_code"]), ("adfu_still_present_at_timeout", 3))

    def test_no_adfu(self):
        _, s = run_fixture("g3_no_adfu", timeout=20)
        self.assertEqual((s["outcome"], s["exit_code"]), ("adfu_never_seen", 2))

    def test_no_return(self):
        _, s = run_fixture("g3_no_return", timeout=20)
        self.assertEqual((s["outcome"], s["exit_code"]), ("adfu_exited_but_app_not_back", 4))

    def test_flaky_ioreg_and_msc_return(self):
        w, s = run_fixture("g3_flaky_ioreg")
        self.assertEqual(s["exit_code"], 0)
        self.assertEqual(s["failed_polls"], 7)
        self.assertEqual(s["app_back_id"], "10d6:b00b")
        self.assertEqual(s["adfu_appearances"], 1)  # failed polls do not count as transitions
        self.assertIn("poll_failed", [e["event"] for e in w.events])

    def test_crashloop(self):
        w, s = run_fixture("crashloop")
        self.assertEqual(s["exit_code"], 0)
        self.assertEqual([e["event"] for e in w.events].count("app_appeared"), 3)

    def test_adfu_at_start(self):
        _, s = run_fixture("adfu_at_start")
        self.assertTrue(s["adfu_present_at_start"])
        self.assertEqual(s["outcome"], "roundtrip_ok_but_adfu_was_present_at_start")

    def test_same_snapshot_adfu_gone_and_app_back(self):
        src = ScriptedSource([(devs(synth.CDC), 3), (devs(synth.ADFU), 3), (devs(synth.CDC), 1)])
        w = adfu_wait.AdfuWaiter(src, source_name="fake", timeout_s=5, linger_s=0.1,
                                 clock=adfu_wait.VirtualClock(), out=lambda s: None)
        s = w.run()
        self.assertEqual(s["exit_code"], 0)
        self.assertEqual(s["app_back_s"], s["adfu_last_gone_s"])

    def test_interrupt(self):
        def stop(w):
            if w.polls == 5:
                w.stop_requested = True
        _, s = run_fixture("g3_success", on_poll=stop)
        self.assertEqual((s["outcome"], s["exit_code"]), ("interrupted", 130))


class TestHeartbeatAndLog(unittest.TestCase):
    def test_lock_heartbeat_lifecycle_and_log(self):
        seen = []
        with TempDir() as d:
            log = d / "log.json"

            def probe(w):
                hb = adfu_wait.read_heartbeat(d)
                seen.append((hb["state"], hb["adfu_seen"], adfu_wait.lock_is_held(d), hb["virtual_clock"]))
                if w.polls == 1:
                    with self.assertRaises(adfu_wait.AlreadyRunning):
                        adfu_wait.WaiterLock(d).acquire()
            run_fixture("g3_success", state_dir=d, log=log, on_poll=probe)
            self.assertEqual(seen[0], ("armed", False, True, True))
            states = [x[0] for x in seen]
            self.assertIn("adfu_present", states)
            self.assertIn("adfu_gone", states)
            self.assertEqual(states[-1], "app_back")
            self.assertTrue(all(x[2] for x in seen))
            self.assertFalse(adfu_wait.lock_is_held(d))
            self.assertIsNone(adfu_wait.read_heartbeat(d))
            data = json.loads(log.read_text())
            self.assertTrue(data["final"])
            self.assertEqual(data["summary"]["outcome"], "roundtrip_ok")
            self.assertEqual(data["events"][2]["event"], "adfu_appeared")
            self.assertIn("wall", data["events"][0])

    def test_degraded_after_failures(self):
        src = ScriptedSource([(devs(synth.CDC), 2), (None, 5), (devs(synth.CDC), 1)])
        states = []
        with TempDir() as d:
            w = adfu_wait.AdfuWaiter(src, source_name="fake", timeout_s=1, state_dir=d,
                                     clock=adfu_wait.VirtualClock(), out=lambda s: None,
                                     on_poll=lambda w: states.append(adfu_wait.read_heartbeat(d)["state"]))
            w.run()
        self.assertEqual(states[:8], ["armed", "armed", "armed", "armed", "degraded", "degraded",
                                      "degraded", "armed"])

    def test_check_waiter_against_virtual_clock_waiter(self):
        with TempDir() as d:
            res = []
            run_fixture("g3_success", state_dir=d,
                        on_poll=lambda w: res.append(adfu_wait.check_waiter(d, require_real_source=False))
                        if w.polls == 2 else None)
            self.assertFalse(res[0][0])

    def test_check_waiter_ok_with_fake_waiter(self):
        with TempDir() as d, FakeWaiter(d):
            ok, reason = adfu_wait.check_waiter(d, require_real_source=True)
            self.assertTrue(ok, reason)

    def test_real_clock_waiter_is_accepted_while_armed(self):
        # A waiter on the real clock (fake device source) is seen as armed by
        # check_waiter(require_real_source=False) while it polls.
        src = ScriptedSource([(devs(synth.CDC), 1)])
        res = []
        with TempDir() as d:
            w = adfu_wait.AdfuWaiter(src, source_name="fake", timeout_s=30, interval_s=0.005,
                                     state_dir=d, out=lambda s: None)

            def probe(w):
                if w.polls == 3:
                    res.append(adfu_wait.check_waiter(d, require_real_source=False))
                    res.append(adfu_wait.check_waiter(d, require_real_source=True))
                    w.stop_requested = True
            w.on_poll = probe
            w.run()
        self.assertTrue(res[0][0], res[0][1])
        self.assertFalse(res[1][0])


class TestCli(unittest.TestCase):
    def _run(self, *args):
        return subprocess.run([sys.executable, str(HOST / "adfu_wait.py")] + list(args),
                              capture_output=True, text=True, timeout=60)

    def test_cli_fixtures_exit_codes(self):
        with TempDir() as d:
            for name, code in (("g3_success", 0), ("g3_no_adfu", 2), ("g3_hang", 3), ("g3_no_return", 4)):
                with self.subTest(name=name):
                    log = d / (name + ".json")
                    r = self._run("--fake-ioreg", str(FIX / (name + ".ioreg")), "--state-dir", str(d / "run"),
                                  "--log", str(log), "--timeout", "20")
                    self.assertEqual(r.returncode, code, r.stdout + r.stderr)
                    self.assertTrue(json.loads(log.read_text())["final"])
                    r2 = self._run("--summarize", str(log))
                    self.assertEqual(r2.returncode, code)
                    self.assertIn("outcome", r2.stdout)

    def test_cli_status_fake(self):
        r = self._run("--status", "--fake-ioreg", str(FIX / "g3_success.ioreg"))
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("ready for G3", r.stdout)
        r = self._run("--status", "--fake-ioreg", str(FIX / "adfu_at_start.ioreg"))
        self.assertEqual(r.returncode, 1)

    def test_cli_second_waiter_refused(self):
        with TempDir() as d, FakeWaiter(d):
            r = self._run("--fake-ioreg", str(FIX / "g3_success.ioreg"), "--state-dir", str(d),
                          "--log", str(d / "x.json"))
            self.assertEqual(r.returncode, 5)
            self.assertIn("refused", r.stderr)

    def test_cli_bad_interval(self):
        self.assertEqual(self._run("--interval", "0", "--fake-ioreg", str(FIX / "g3_success.ioreg")).returncode, 5)


class TestLiteralIoregText(unittest.TestCase):
    """Hand-written text in the exact `ioreg -p IOUSB -l -w0` shape (IDs in decimal)."""

    TEXT = "\n".join([
        "+-o Root  <class IORegistryEntry, id 0x100000100, retain 20>",
        "  +-o AppleT8103USBXHCI@00000000  <class AppleT8103USBXHCI, id 0x1, registered, matched, active, busy 0>",
        "    +-o ADFU Device@00100000  <class IOUSBHostDevice, id 0x2, registered, matched, active, busy 0>",
        "    |   {",
        '    |     "idProduct" = 4310',
        '    |     "USB Product Name" = "ADFU"',
        '    |     "idVendor" = 4310',
        "    |   }",
        "    +-o USB-CDC@00200000  <class IOUSBHostDevice, id 0x3, registered, matched, active, busy 0>",
        "    |   {",
        '    |     "idProduct" = 45066',
        '    |     "idVendor" = 4310',
        "    |   }",
        "    +-o USB-MSC@00300000  <class IOUSBHostDevice, id 0x4, registered, matched, active, busy 0>",
        "    |   {",
        '    |     "idProduct" = 45067',
        '    |     "idVendor" = 4310',
        "    |   }",
        "    +-o Foreign@00400000  <class IOUSBHostDevice, id 0x5, registered, matched, active, busy 0>",
        "    |   {",
        '    |     "idProduct" = 4310',
        '    |     "idVendor" = 1234',
        "    |   }",
        "    +-o ADFU Iface@00500000  <class IOUSBHostInterface, id 0x6, registered, matched, active, busy 0>",
        "        {",
        '          "idProduct" = 4310',
        '          "idVendor" = 4310',
        "        }",
    ])

    def test_decimal_ids_are_classified_exactly(self):
        from usb_ioreg import parse_ioreg, summarize_actions
        got = [(d.key, d.is_adfu, d.is_cdc, d.is_msc) for d in parse_ioreg(self.TEXT)]
        self.assertEqual(got, [("10d6:10d6", True, False, False), ("10d6:b00a", False, True, False),
                               ("10d6:b00b", False, False, True), ("04d2:10d6", False, False, False)])
        self.assertEqual(summarize_actions(parse_ioreg(self.TEXT)),
                         {"adfu": 1, "cdc": 1, "msc": 1, "other_actions": 0})


if __name__ == "__main__":
    unittest.main()
