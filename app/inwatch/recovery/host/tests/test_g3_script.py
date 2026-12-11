"""Tests for g3_roundtrip.sh. Python is replaced by a recorder script
($G3_PYTHON), so no real tool is ever started from these tests."""
from __future__ import annotations

import os
import stat
import subprocess
import unittest
from pathlib import Path

from fakes import HOST, TempDir

SCRIPT = HOST / "g3_roundtrip.sh"

RECORDER = r"""#!/usr/bin/env bash
# Fake python: records its arguments and simulates outcomes. Runs nothing.
echo "$*" >> "$REC"
case "$*" in
  *adfu_wait.py\ --status*) exit "${FAKE_STATUS_RC:-0}" ;;
  *adfu_wait.py\ --summarize*) echo "fake summary"; exit 0 ;;
  *adfu_wait.py*) sleep 0.3; exit "${FAKE_WAITER_RC:-0}" ;;
  *at_safe.py\ --check-waiter*) exit "${FAKE_CHECK_RC:-0}" ;;
  *at_safe.py*) exit "${FAKE_SEND_RC:-0}" ;;
  *adfu_ro\ roundtrip*) exit "${FAKE_EXIT_RC:-0}" ;;
esac
exit 99
"""


class TestG3Script(unittest.TestCase):
    def run_script(self, args, stdin="", **env_extra):
        with TempDir() as d:
            rec = d / "rec.txt"
            rec.write_text("")
            fake = d / "fakepy"
            fake.write_text(RECORDER)
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
            loader = d / "loader.bin"
            loader.write_bytes(b"fake")
            args = [a.replace("@LOADER@", str(loader)) for a in args]
            env = dict(os.environ, G3_PYTHON=str(fake), REC=str(rec), G3_STATE_DIR=str(d / "run"),
                       G3_LOG_DIR=str(d / "logs"), G3_ADFU_PYTHON=str(fake))
            env.pop("G3_ALLOW_NONTTY_CONFIRM", None)
            env.update(env_extra)
            r = subprocess.run(["bash", str(SCRIPT)] + args, input=stdin, capture_output=True,
                               text=True, env=env, timeout=60)
            return r, rec.read_text().splitlines()

    def test_syntax(self):
        self.assertEqual(subprocess.run(["bash", "-n", str(SCRIPT)]).returncode, 0)

    def test_default_is_dry_run(self):
        r, calls = self.run_script([])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("G3  -  ADFU ROUND TRIP", r.stdout)
        self.assertIn("DRY RUN", r.stdout)
        self.assertIn("AT+WRX=adfu", r.stdout)
        self.assertEqual(calls, [])

    def test_explicit_dry_run_and_approval_only(self):
        for args in (["--dry-run"], ["--i-have-user-approval-for-G3"],
                     ["--real", "--dry-run", "--i-have-user-approval-for-G3"]):
            with self.subTest(args=args):
                r, calls = self.run_script(args)
                self.assertEqual(r.returncode, 0)
                self.assertIn("DRY RUN", r.stdout)
                self.assertEqual(calls, [])

    def test_real_without_approval_refused(self):
        r, calls = self.run_script(["--real"])
        self.assertEqual(r.returncode, 2)
        self.assertIn("REFUSED", r.stderr)
        self.assertEqual(calls, [])

    def test_unknown_argument(self):
        r, calls = self.run_script(["--i-have-user-approval"])
        self.assertEqual(r.returncode, 2)
        self.assertEqual(calls, [])

    def test_real_needs_tty(self):
        r, calls = self.run_script(["--real", "--i-have-user-approval-for-G3", "--loader=@LOADER@"], stdin="G3\n")
        self.assertEqual(r.returncode, 2)
        self.assertIn("interactive terminal", r.stderr)
        self.assertEqual(calls, [])

    def test_wrong_confirmation(self):
        for answer in ("no\n", "g3\n", "G3 \n", "\n", ""):
            with self.subTest(answer=answer):
                r, calls = self.run_script(["--real", "--i-have-user-approval-for-G3", "--loader=@LOADER@"], stdin=answer,
                                           G3_ALLOW_NONTTY_CONFIRM="1")
                self.assertEqual(r.returncode, 2)
                self.assertEqual(calls, [])

    def test_full_sequence_with_fakes(self):
        r, calls = self.run_script(["--real", "--i-have-user-approval-for-G3", "--loader=@LOADER@"], stdin="G3\n",
                                   G3_ALLOW_NONTTY_CONFIRM="1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        kinds = []
        for c in calls:
            if "adfu_wait.py --status" in c:
                kinds.append("status")
            elif "adfu_wait.py --summarize" in c:
                kinds.append("summary")
            elif "adfu_wait.py" in c:
                kinds.append("waiter")
            elif "--check-waiter" in c:
                kinds.append("check")
            elif "at_safe.py" in c:
                kinds.append("send")
            elif "adfu_ro roundtrip" in c:
                kinds.append("exit")
        self.assertEqual(kinds, ["status", "waiter", "check", "send", "exit", "summary"])
        ex = [c for c in calls if "adfu_ro roundtrip" in c][0]
        self.assertIn("--real --i-have-user-approval-for-G3", ex)
        self.assertNotIn("dump", ex)
        send = [c for c in calls if "at_safe.py" in c and "--check-waiter" not in c][0]
        self.assertTrue(send.endswith("--real --i-have-user-approval-for-G3 --state-dir %s AT+WRX=adfu"
                                      % send.split("--state-dir ")[1].split(" ")[0]))
        self.assertIn("RESULT: entered ADFU", r.stdout)

    def test_preflight_failure_sends_nothing(self):
        r, calls = self.run_script(["--real", "--i-have-user-approval-for-G3", "--loader=@LOADER@"], stdin="G3\n",
                                   G3_ALLOW_NONTTY_CONFIRM="1", FAKE_STATUS_RC="1")
        self.assertEqual(r.returncode, 3)
        self.assertFalse(any("at_safe.py" in c for c in calls))

    def test_unarmed_waiter_sends_nothing(self):
        r, calls = self.run_script(["--real", "--i-have-user-approval-for-G3", "--loader=@LOADER@"], stdin="G3\n",
                                   G3_ALLOW_NONTTY_CONFIRM="1", FAKE_CHECK_RC="2")
        self.assertEqual(r.returncode, 3)
        self.assertFalse(any("at_safe.py --real --i-have" in c for c in calls))

    def test_waiter_outcomes_reported(self):
        for rc, text in (("2", "never appeared"), ("3", "hang"), ("4", "did not come back")):
            with self.subTest(rc=rc):
                r, _ = self.run_script(["--real", "--i-have-user-approval-for-G3", "--loader=@LOADER@"], stdin="G3\n",
                                       G3_ALLOW_NONTTY_CONFIRM="1", FAKE_WAITER_RC=rc)
                self.assertEqual(r.returncode, int(rc))
                self.assertIn(text, r.stdout)


if __name__ == "__main__":
    unittest.main()

    def test_real_without_loader_refused(self):
        r, calls = self.run_script(["--real", "--i-have-user-approval-for-G3"], stdin="G3\n",
                                   G3_ALLOW_NONTTY_CONFIRM="1")
        self.assertEqual(r.returncode, 2)
        self.assertIn("--loader", r.stderr)
        self.assertEqual(calls, [])

    def test_failed_exit_is_reported(self):
        r, calls = self.run_script(["--real", "--i-have-user-approval-for-G3", "--loader=@LOADER@"],
                                   stdin="G3\n", G3_ALLOW_NONTTY_CONFIRM="1", FAKE_EXIT_RC="4")
        self.assertIn("adfu_ro roundtrip exit code: 4", r.stdout)
        self.assertIn("Do NOT unplug", r.stdout)
