#!/usr/bin/env python3
"""Passive ADFU waiter (a private note section 1 item 6a). Read-only, safe to run anytime.

Start this BEFORE anything is sent to the watch. It polls the macOS I/O
Registry (`ioreg -p IOUSB -l -w0`) about every 50 ms and records, with
timestamps:

  * the Actions devices present at start (10d6:b00a CDC / 10d6:b00b MSC),
  * when the app device disappears,
  * when ROM ADFU 10d6:10d6 appears and when it disappears again
    (nothing talks to it, so a disappearance is consistent with the ROM's
    own no-host timeout exit),
  * whether 10d6:b00a / 10d6:b00b reappears afterwards (normal boot).

It never opens a USB device or a serial port. While running it holds a lock
file and refreshes a heartbeat file in the state directory; at_safe.py and
adfu_on_cdc.py refuse to send `AT+WRX=adfu` unless that heartbeat shows an
armed waiter.

Exit codes:
  0  round trip observed: ADFU appeared, disappeared, app device came back
  2  ADFU never appeared before the timeout
  3  ADFU still present at the timeout (hang)
  4  ADFU appeared and disappeared, but the app device did not come back
  5  setup problem (another waiter is running, bad arguments)
  130 interrupted (SIGINT/SIGTERM); the log is still written

Examples:
  python3 adfu_wait.py --status
  python3 adfu_wait.py --timeout 90 --log logs/g3.json
  python3 adfu_wait.py --fake-ioreg tests/fixtures/g3_success.ioreg
  python3 adfu_wait.py --summarize logs/g3.json
"""
from __future__ import annotations

import argparse
import datetime as _dt
import errno
import fcntl
import json
import math
import os
import signal
import sys
import time
from pathlib import Path
from typing import Callable, List, Optional, Tuple

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from usb_ioreg import (  # noqa: E402
    FakeIoregSequence, IoregSource, UsbDevice, summarize_actions,
)

TOOL = "adfu_wait"
HEARTBEAT_NAME = "adfu_wait.heartbeat.json"
LOCK_NAME = "adfu_wait.lock"

EXIT_OK = 0
EXIT_NO_ADFU = 2
EXIT_ADFU_STUCK = 3
EXIT_NO_APP_RETURN = 4
EXIT_SETUP = 5
EXIT_INTERRUPTED = 130

DEGRADED_AFTER_FAILS = 3  # consecutive failed ioreg polls -> heartbeat "degraded"


def default_state_dir() -> Path:
    return HERE / "run"


def default_log_dir() -> Path:
    return HERE / "logs"


def _iso(wall: float) -> str:
    return _dt.datetime.fromtimestamp(wall).astimezone().isoformat(timespec="milliseconds")


def _atomic_write_json(path: Path, obj: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp.%d" % os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, sort_keys=False)
        f.write("\n")
    os.replace(tmp, path)


# ---------------------------------------------------------------- lock / heartbeat

class AlreadyRunning(RuntimeError):
    pass


class WaiterLock:
    """Exclusive flock on <state_dir>/adfu_wait.lock while a waiter runs."""

    def __init__(self, state_dir: Path):
        self.path = Path(state_dir) / LOCK_NAME
        self._fd: Optional[int] = None

    def acquire(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self.path), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            os.close(fd)
            if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                raise AlreadyRunning("another adfu_wait holds %s" % self.path)
            raise
        os.ftruncate(fd, 0)
        os.write(fd, ("%d\n" % os.getpid()).encode())
        self._fd = fd

    def release(self) -> None:
        if self._fd is not None:
            try:
                fcntl.flock(self._fd, fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None


def lock_is_held(state_dir: Path) -> bool:
    """True if some process currently holds the waiter lock (non-destructive probe)."""
    path = Path(state_dir) / LOCK_NAME
    if not path.exists():
        return False
    fd = os.open(str(path), os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            if e.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                return True
            raise
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def read_heartbeat(state_dir: Path) -> Optional[dict]:
    try:
        return json.loads((Path(state_dir) / HEARTBEAT_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def lock_holder_pid(state_dir: Path) -> Optional[int]:
    """PID that the current lock holder wrote into the lock file, or None."""
    try:
        text = (Path(state_dir) / LOCK_NAME).read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return int(text) if text.isdigit() else None


def _finite_number(value) -> Optional[float]:
    """float(value) for a real JSON number that is finite; None for anything else.

    Rejects bools, strings ("nan", "1e9"), NaN and +/-inf, so a hand-made or
    corrupted heartbeat cannot slip past the age/deadline arithmetic.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def check_waiter(state_dir: Path, *, require_real_source: bool, now: Optional[float] = None,
                 max_age_s: float = 2.0, min_remaining_s: float = 20.0) -> Tuple[bool, str]:
    """Is an armed waiter running right now? Returns (ok, reason).

    Armed means: lock held, heartbeat fresh, polling succeeds, ADFU not seen
    yet, and enough time left before the waiter's own deadline.
    """
    now = time.time() if now is None else now
    if not lock_is_held(state_dir):
        return False, "no adfu_wait is running (lock %s not held)" % (Path(state_dir) / LOCK_NAME)
    hb = read_heartbeat(state_dir)
    if hb is None or hb.get("tool") != TOOL:
        return False, "no readable heartbeat in %s" % state_dir
    pid = hb.get("pid")
    if type(pid) is not int or pid <= 0 or not _pid_alive(pid):
        return False, "heartbeat pid %r is not alive" % (pid,)
    holder = lock_holder_pid(state_dir)
    if holder != pid:
        return False, "heartbeat pid %d is not the lock holder (lock file names %r)" % (pid, holder)
    if hb.get("virtual_clock") is not False:
        return False, "waiter runs on a virtual clock (test mode) or does not say"
    if require_real_source and hb.get("source") != "ioreg":
        return False, "waiter watches source %r, not the real ioreg" % hb.get("source")
    beat = _finite_number(hb.get("heartbeat_wall"))
    if beat is None:
        return False, "heartbeat time %r is not a finite number" % (hb.get("heartbeat_wall"),)
    age = now - beat
    if age > max_age_s or age < -1.0:
        return False, "heartbeat is stale (%.2f s old)" % age
    if hb.get("state") != "armed":
        return False, "waiter state is %r, not 'armed'" % hb.get("state")
    if hb.get("adfu_seen") is not False:
        return False, "waiter has already seen ADFU (or does not say)"
    deadline = _finite_number(hb.get("deadline_wall"))
    if deadline is None:
        return False, "waiter deadline %r is not a finite number" % (hb.get("deadline_wall"),)
    remaining = deadline - now
    if remaining < min_remaining_s:
        return False, "waiter has only %.1f s left (< %.0f s)" % (remaining, min_remaining_s)
    return True, "armed waiter pid %d, %.1f s left, heartbeat %.2f s old" % (pid, remaining, age)


# ---------------------------------------------------------------- clocks

class RealClock:
    virtual = False

    def mono(self) -> float:
        return time.monotonic()

    def wall(self) -> float:
        return time.time()

    def sleep(self, dt: float) -> None:
        if dt > 0:
            time.sleep(dt)


class VirtualClock:
    """Deterministic clock for tests: sleep() only advances time."""

    virtual = True

    def __init__(self, start_wall: float = 1_765_400_000.0):
        self._t = 0.0
        self._wall0 = start_wall

    def mono(self) -> float:
        return self._t

    def wall(self) -> float:
        return self._wall0 + self._t

    def sleep(self, dt: float) -> None:
        self._t += max(dt, 0.0)


# ---------------------------------------------------------------- waiter

class _Stop(Exception):
    pass


class AdfuWaiter:
    def __init__(self, source: Callable[[], Optional[List[UsbDevice]]], *, source_name: str,
                 timeout_s: float = 120.0, interval_s: float = 0.05, linger_s: float = 2.0,
                 state_dir: Optional[Path] = None, log_path: Optional[Path] = None,
                 clock=None, out: Callable[[str], None] = print,
                 on_poll: Optional[Callable[["AdfuWaiter"], None]] = None):
        self.source = source
        self.source_name = source_name
        self.timeout_s = float(timeout_s)
        self.interval_s = float(interval_s)
        self.linger_s = float(linger_s)
        self.state_dir = Path(state_dir) if state_dir else None
        self.log_path = Path(log_path) if log_path else None
        self.clock = clock or RealClock()
        self.out = out
        self.on_poll = on_poll
        self.events: List[dict] = []
        self.state = "starting"
        self.stop_requested = False
        # observations
        self.polls = 0
        self.failed_polls = 0
        self._consec_fail = 0
        self.max_poll_gap_s = 0.0
        self.adfu_present_at_start = False
        self.adfu_first_seen: Optional[float] = None
        self.adfu_last_gone: Optional[float] = None
        self.adfu_appearances = 0
        self.app_gone_before_adfu: Optional[float] = None
        self.app_back: Optional[float] = None
        self.app_back_id: Optional[str] = None
        self._prev: Optional[dict] = None
        self._t0 = 0.0
        self._wall0 = 0.0
        self._lock: Optional[WaiterLock] = None

    # -- helpers
    def _rel(self) -> float:
        return self.clock.mono() - self._t0

    def _event(self, name: str, **detail) -> None:
        t = self._rel()
        ev = {"t": round(t, 3), "wall": _iso(self._wall0 + t), "event": name}
        ev.update(detail)
        self.events.append(ev)
        extra = " ".join("%s=%s" % (k, v) for k, v in detail.items() if k != "devices")
        self.out("[%8.3f s] %s %s" % (t, name, extra))
        self._write_log(final=False)

    def _heartbeat(self) -> None:
        if not self.state_dir:
            return
        wall = self.clock.wall()
        _atomic_write_json(self.state_dir / HEARTBEAT_NAME, {
            "tool": TOOL,
            "pid": os.getpid(),
            "source": self.source_name,
            "virtual_clock": bool(self.clock.virtual),
            "state": self.state,
            "adfu_seen": self.adfu_first_seen is not None or self.adfu_present_at_start,
            "polls": self.polls,
            "failed_polls": self.failed_polls,
            "interval_s": self.interval_s,
            "started_wall": self._wall0,
            "heartbeat_wall": wall,
            "deadline_wall": self._wall0 + self.timeout_s,
            "log_path": str(self.log_path) if self.log_path else None,
        })

    def _process(self, devs: List[UsbDevice]) -> None:
        cur = {
            "adfu": sorted(d.key for d in devs if d.is_adfu),
            "app": sorted(d.key for d in devs if d.is_app),
        }
        actions = [d.to_json() for d in devs if d.is_actions]
        if self._prev is None:
            self._event("initial", counts=summarize_actions(devs), devices=actions)
            if cur["adfu"]:
                self.adfu_present_at_start = True
                self.adfu_appearances += 1
                self._event("adfu_present_at_start", ids=",".join(cur["adfu"]))
            self._prev = cur
            return
        prev = self._prev
        # ADFU transitions first, so an app device that appears in the same
        # snapshot as ADFU disappearing still counts as the return to normal boot.
        if cur["adfu"] != prev["adfu"]:
            if cur["adfu"] and not prev["adfu"]:
                self.adfu_appearances += 1
                if self.adfu_first_seen is None:
                    self.adfu_first_seen = self._rel()
                self._event("adfu_appeared", ids=",".join(cur["adfu"]), devices=actions)
            elif prev["adfu"] and not cur["adfu"]:
                self.adfu_last_gone = self._rel()
                self._event("adfu_disappeared", ids=",".join(prev["adfu"]))
        if cur["app"] != prev["app"]:
            if cur["app"] and not prev["app"]:
                self._event("app_appeared", ids=",".join(cur["app"]), devices=actions)
                if self.adfu_last_gone is not None and not cur["adfu"] and self.app_back is None:
                    self.app_back = self._rel()
                    self.app_back_id = ",".join(cur["app"])
            elif prev["app"] and not cur["app"]:
                self._event("app_disappeared", ids=",".join(prev["app"]))
                if self.adfu_first_seen is None and self.app_gone_before_adfu is None:
                    self.app_gone_before_adfu = self._rel()
            else:
                self._event("app_changed", ids=",".join(cur["app"]), was=",".join(prev["app"]))
        self._prev = cur

    def _update_state(self) -> None:
        if self._prev is None:
            self.state = "degraded" if self._consec_fail else "starting"
            return
        adfu_now = bool(self._prev["adfu"])
        if self.app_back is not None:
            self.state = "app_back"
        elif adfu_now:
            self.state = "adfu_present"
        elif self.adfu_last_gone is not None:
            self.state = "adfu_gone"
        elif self._consec_fail >= DEGRADED_AFTER_FAILS:
            self.state = "degraded"
        else:
            self.state = "armed"

    # -- results
    def summary(self, interrupted: bool = False) -> dict:
        adfu_now = bool(self._prev and self._prev["adfu"])
        entered = self.adfu_first_seen is not None or self.adfu_present_at_start
        exit_seen = self.adfu_last_gone is not None
        back = self.app_back is not None
        if interrupted:
            outcome, code = "interrupted", EXIT_INTERRUPTED
        elif entered and exit_seen and back and not adfu_now:
            outcome = ("roundtrip_ok_but_adfu_was_present_at_start" if self.adfu_present_at_start
                       else "roundtrip_ok")
            code = EXIT_OK
        elif not entered:
            outcome, code = "adfu_never_seen", EXIT_NO_ADFU
        elif adfu_now:
            outcome, code = "adfu_still_present_at_timeout", EXIT_ADFU_STUCK
        else:
            outcome, code = "adfu_exited_but_app_not_back", EXIT_NO_APP_RETURN
        dur = None
        if self.adfu_first_seen is not None and self.adfu_last_gone is not None:
            dur = round(self.adfu_last_gone - self.adfu_first_seen, 3)
        r3 = (lambda v: None if v is None else round(v, 3))
        return {
            "outcome": outcome,
            "exit_code": code,
            "entered_adfu": entered,
            "adfu_present_at_start": self.adfu_present_at_start,
            "adfu_appearances": self.adfu_appearances,
            "adfu_first_seen_s": r3(self.adfu_first_seen),
            "adfu_exit_seen": exit_seen,
            "adfu_last_gone_s": r3(self.adfu_last_gone),
            "adfu_visible_duration_s": dur,
            "app_gone_before_adfu_s": r3(self.app_gone_before_adfu),
            "normal_boot_back": back,
            "app_back_s": r3(self.app_back),
            "app_back_id": self.app_back_id,
            "polls": self.polls,
            "failed_polls": self.failed_polls,
            "max_poll_gap_s": round(self.max_poll_gap_s, 3),
            "note": ("Times are seconds after the waiter started. The waiter is passive: an "
                     "ADFU disappearance with no host talking is consistent with the ROM "
                     "no-host timeout exit, but the mechanism itself is not observable here."),
        }

    def _write_log(self, final: bool, interrupted: bool = False) -> None:
        if not self.log_path:
            return
        _atomic_write_json(self.log_path, {
            "tool": TOOL,
            "version": 1,
            "final": final,
            "source": self.source_name,
            "virtual_clock": bool(self.clock.virtual),
            "started": _iso(self._wall0),
            "timeout_s": self.timeout_s,
            "interval_s": self.interval_s,
            "linger_s": self.linger_s,
            "summary": self.summary(interrupted=interrupted),
            "events": self.events,
        })

    # -- main loop
    def run(self) -> dict:
        self._t0 = self.clock.mono()
        self._wall0 = self.clock.wall()
        if self.state_dir:
            self._lock = WaiterLock(self.state_dir)
            self._lock.acquire()  # raises AlreadyRunning
        interrupted = False
        try:
            self.out("adfu_wait: source=%s interval=%.3fs timeout=%.1fs log=%s" % (
                self.source_name, self.interval_s, self.timeout_s, self.log_path))
            last_poll: Optional[float] = None
            while True:
                if self.stop_requested:
                    raise _Stop()
                start = self.clock.mono()
                if last_poll is not None:
                    self.max_poll_gap_s = max(self.max_poll_gap_s, start - last_poll)
                last_poll = start
                devs = self.source()
                self.polls += 1
                if devs is None:
                    self.failed_polls += 1
                    self._consec_fail += 1
                    if self._consec_fail == 1:
                        self._event("poll_failed")
                else:
                    if self._consec_fail >= DEGRADED_AFTER_FAILS:
                        self._event("poll_recovered", failed=self._consec_fail)
                    self._consec_fail = 0
                    self._process(devs)
                self._update_state()
                self._heartbeat()
                if self.on_poll:
                    self.on_poll(self)
                rel = self._rel()
                if self.app_back is not None and rel - self.app_back >= self.linger_s:
                    break
                if rel >= self.timeout_s:
                    self._event("timeout")
                    break
                self.clock.sleep(self.interval_s - (self.clock.mono() - start))
        except (_Stop, KeyboardInterrupt):
            interrupted = True
            self._event("interrupted")
        finally:
            self.state = "done"
            summ = self.summary(interrupted=interrupted)
            self._write_log(final=True, interrupted=interrupted)
            if self.state_dir:
                try:
                    os.unlink(str(self.state_dir / HEARTBEAT_NAME))
                except OSError:
                    pass
                if self._lock:
                    self._lock.release()
        return summ


# ---------------------------------------------------------------- CLI

def print_summary(summ: dict, out=print) -> None:
    out("---- adfu_wait summary ----")
    out("outcome            : %s (exit %s)" % (summ["outcome"], summ["exit_code"]))
    out("entered ADFU       : %s (first seen at %s s, appearances %s)" % (
        summ["entered_adfu"], summ["adfu_first_seen_s"], summ["adfu_appearances"]))
    out("ADFU exit seen     : %s (gone at %s s, visible %s s)" % (
        summ["adfu_exit_seen"], summ["adfu_last_gone_s"], summ["adfu_visible_duration_s"]))
    out("normal boot back   : %s (%s at %s s)" % (
        summ["normal_boot_back"], summ["app_back_id"], summ["app_back_s"]))
    out("polls              : %s (failed %s, max gap %s s)" % (
        summ["polls"], summ["failed_polls"], summ["max_poll_gap_s"]))


def cmd_status(source, out=print) -> int:
    devs = source()
    if devs is None:
        out("ioreg failed")
        return 1
    counts = summarize_actions(devs)
    for d in devs:
        if d.is_actions:
            out("%s  %s  %s" % (d.key, d.name, d.to_json().get("locationID", "")))
    out("counts: %s" % json.dumps(counts, sort_keys=True))
    ok = counts["cdc"] == 1 and counts["adfu"] == 0 and counts["msc"] == 0
    out("ready for G3 (exactly one 10d6:b00a, no ADFU, no MSC): %s" % ("yes" if ok else "no"))
    return 0 if ok else 1


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                 allow_abbrev=False)
    ap.add_argument("--timeout", type=float, default=120.0, help="total seconds to watch (default 120)")
    ap.add_argument("--interval", type=float, default=0.05, help="poll interval in seconds (default 0.05)")
    ap.add_argument("--linger", type=float, default=2.0,
                    help="keep watching this long after the app device returns (default 2)")
    ap.add_argument("--log", type=Path, help="JSON log path (default logs/adfu_wait_<time>.json)")
    ap.add_argument("--state-dir", type=Path, default=None,
                    help="lock/heartbeat directory (default: run/ next to this script)")
    ap.add_argument("--fake-ioreg", type=Path, action="append", metavar="FILE",
                    help="replay a recorded/synthesised ioreg sequence instead of running ioreg "
                         "(repeatable; files are concatenated)")
    ap.add_argument("--fake-realtime", action="store_true",
                    help="with --fake-ioreg, sleep for real instead of using a virtual clock")
    ap.add_argument("--status", action="store_true", help="take one snapshot, print Actions devices, exit")
    ap.add_argument("--summarize", type=Path, metavar="LOG", help="print the summary of a JSON log and exit")
    ap.add_argument("--quiet", action="store_true")
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.summarize:
        data = json.loads(args.summarize.read_text(encoding="utf-8"))
        print_summary(data["summary"])
        return int(data["summary"]["exit_code"])
    if args.interval <= 0 or args.interval > 1.0 or args.timeout <= 0:
        print("bad --interval/--timeout", file=sys.stderr)
        return EXIT_SETUP
    if args.fake_ioreg:
        source = FakeIoregSequence.from_files(args.fake_ioreg)
        source_name = "fake"
        clock = RealClock() if args.fake_realtime else VirtualClock()
    else:
        source = IoregSource()
        source_name = "ioreg"
        clock = RealClock()
    if args.status:
        return cmd_status(source)
    state_dir = args.state_dir or default_state_dir()
    log = args.log or (default_log_dir() / ("adfu_wait_%s.json" % time.strftime("%Y%m%d_%H%M%S")))
    out = (lambda s: None) if args.quiet else (lambda s: print(s, flush=True))
    waiter = AdfuWaiter(source, source_name=source_name, timeout_s=args.timeout,
                        interval_s=args.interval, linger_s=args.linger, state_dir=state_dir,
                        log_path=log, clock=clock, out=out)

    def _on_signal(signum, frame):
        waiter.stop_requested = True

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    try:
        summ = waiter.run()
    except AlreadyRunning as e:
        print("refused: %s" % e, file=sys.stderr)
        return EXIT_SETUP
    if not args.quiet:
        print_summary(summ)
        print("log: %s" % log)
    return int(summ["exit_code"])


if __name__ == "__main__":
    sys.exit(main())
