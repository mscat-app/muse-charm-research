#!/usr/bin/env python3
"""Send AT+WRX=adfu the moment the CDC port appears (a private note section 1 item 6b).

For crash-loop cases where the app only stays up briefly: poll the I/O Registry
(read-only) for 10d6:b00a and, as soon as it appears, open the single
/dev/cu.usbmodem* port and write the one pre-computed `AT+WRX=adfu` frame from
at_safe.py. Stops as soon as ROM ADFU (10d6:10d6) is seen.

Same gates as at_safe.py: --i-have-user-approval-for-G3 and an armed
adfu_wait.py (checked at start and again right before every send; once the
waiter has seen ADFU it is no longer armed, so no further send can happen).
At most --max-attempts sends happen in total (successful ones included), and
none at all after a write that failed midway.

Dry run by default: it watches (read-only) and prints when it would send.
`--real` is required to open the port.

Exit codes: 0 sent and ADFU seen (dry run: would have sent), 2 refused,
3 every send attempt failed, 4 ADFU already present before any send,
5 timeout without CDC appearing, 6 sent but ADFU not seen before the timeout.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Callable, List, Optional

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import adfu_wait  # noqa: E402
import at_safe  # noqa: E402
from usb_ioreg import FakeIoregSequence, IoregSource, summarize_actions  # noqa: E402

EXIT_OK = 0
EXIT_REFUSED = 2
EXIT_SEND_FAILED = 3
EXIT_ADFU_ALREADY = 4
EXIT_NO_CDC = 5
EXIT_NO_ADFU_AFTER_SEND = 6


SEND_OK = "sent"
SEND_NOT_STARTED = "not_sent"      # the port never opened; nothing reached the wire
SEND_WRITE_ERROR = "write_error"   # failed during/after the write; part of a frame may be out


def _try_send(frame: bytes, *, port_path: Optional[str], lister, factory, clock,
              port_wait_s: float, out) -> str:
    """Open the port (retrying while the node appears) and write the frame once.

    Only failures *before* the write are retried. Once guarded_write() has been
    entered, any error ends the attempt with SEND_WRITE_ERROR and the caller
    must not send again: a retry after a partial write would put two frames
    back to back on the wire, which the firmware's prefix matcher would see as
    one unknown command at best.
    """
    from serial_io import PORT_RE
    if port_path is not None and not PORT_RE.match(port_path):
        raise at_safe.Refused("--port must look like /dev/cu.usbmodem*, got %r" % port_path)
    deadline = clock.mono() + port_wait_s
    last_err = "port node did not appear"
    while clock.mono() < deadline:
        ports = lister()
        if port_path is not None:
            path = port_path if port_path in ports else None
        else:
            if len(ports) > 1:
                raise at_safe.Refused("more than one /dev/cu.usbmodem* port (%s); use --port"
                                      % ", ".join(ports))
            path = ports[0] if ports else None
        if path is not None:
            port = None
            writing = False
            try:
                port = factory(path)
                port.reset_input_buffer()
                writing = True
                at_safe.guarded_write(port, frame)
                out("sent AT+WRX=adfu (%s) to %s" % (frame.hex(" "), path))
                return SEND_OK
            except OSError as e:
                if writing:
                    out("write failed after it started (%s: %s); not retrying" % (path, e))
                    return SEND_WRITE_ERROR
                last_err = "%s: %s" % (path, e)
            finally:
                if port is not None:
                    try:
                        port.close()
                    except OSError:
                        pass
        clock.sleep(0.01)
    out("send attempt failed: %s" % last_err)
    return SEND_NOT_STARTED


def run(*, real: bool, g3_approved: bool, state_dir: Path, timeout_s: float = 120.0,
        interval_s: float = 0.02, port_wait_s: float = 3.0, max_attempts: int = 3,
        require_transition: bool = False, port_path: Optional[str] = None,
        source=None, clock=None, port_factory=None, port_lister=None,
        check=adfu_wait.check_waiter, out: Callable[[str], None] = print) -> int:
    frame = at_safe.encode(at_safe.G3_COMMAND)
    try:
        out("gate: %s" % at_safe.gate_g3(g3_approved, state_dir, require_real_source=real, check=check))
    except at_safe.Refused as e:
        out("refused: %s" % e)
        return EXIT_REFUSED
    clock = clock or adfu_wait.RealClock()
    if source is None:
        source = IoregSource()
    if real:
        if port_lister is None:
            from serial_io import list_cdc_ports
            port_lister = list_cdc_ports
        if port_factory is None:
            from serial_io import open_real_port
            port_factory = open_real_port

    t0 = clock.mono()
    prev_cdc: Optional[bool] = None
    attempts = 0          # total send attempts, successful or not; never more than max_attempts
    sent = False
    write_error = False   # a write failed midway: no further send at all
    out("adfu_on_cdc: %s, watching for 10d6:b00a (timeout %.1f s)" % ("REAL" if real else "DRY RUN", timeout_s))
    while clock.mono() - t0 < timeout_s:
        start = clock.mono()
        devs = source()
        if devs is not None:
            c = summarize_actions(devs)
            rel = clock.mono() - t0
            if c["adfu"]:
                if sent or write_error:
                    out("[%7.3f s] ADFU device present after send" % rel)
                    return EXIT_OK
                out("[%7.3f s] ADFU device already present; nothing sent" % rel)
                return EXIT_ADFU_ALREADY
            cdc_now = c["cdc"] > 0
            rising = cdc_now and (prev_cdc is False or (prev_cdc is None and not require_transition))
            if rising:
                out("[%7.3f s] 10d6:b00a appeared" % rel)
                if c["cdc"] != 1 or c["msc"]:
                    out("ambiguous devices (%s); not sending" % c)
                else:
                    try:
                        at_safe.gate_g3(g3_approved, state_dir, require_real_source=real, check=check)
                    except at_safe.Refused as e:
                        out("refused: %s" % e)
                        return EXIT_NO_ADFU_AFTER_SEND if (sent or write_error) else EXIT_REFUSED
                    if not real:
                        out("DRY RUN: would send AT+WRX=adfu as %s now" % frame.hex(" "))
                        return EXIT_OK
                    if attempts >= max_attempts or write_error:
                        out("not sending again (attempts %d/%d%s); still watching for ADFU"
                            % (attempts, max_attempts, ", earlier write error" if write_error else ""))
                    else:
                        attempts += 1
                        try:
                            res = _try_send(frame, port_path=port_path, lister=port_lister,
                                            factory=port_factory, clock=clock,
                                            port_wait_s=port_wait_s, out=out)
                        except at_safe.Refused as e:
                            out("refused: %s" % e)
                            return EXIT_REFUSED
                        if res == SEND_OK:
                            sent = True
                        elif res == SEND_WRITE_ERROR:
                            write_error = True
                        if not sent and not write_error and attempts >= max_attempts:
                            return EXIT_SEND_FAILED
            prev_cdc = cdc_now
        clock.sleep(interval_s - (clock.mono() - start))
    if sent:
        out("timeout: sent, but no ADFU device seen")
        return EXIT_NO_ADFU_AFTER_SEND
    if attempts:
        out("timeout: no send succeeded%s" % (" (a write failed midway)" if write_error else ""))
        return EXIT_SEND_FAILED
    out("timeout: 10d6:b00a never appeared")
    return EXIT_NO_CDC


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                 allow_abbrev=False)
    ap.add_argument("--real", action="store_true", help="really open the port and send")
    ap.add_argument(at_safe.G3_FLAG, dest="g3", action="store_true", help="user approved step G3")
    ap.add_argument("--state-dir", type=Path, default=None, help="adfu_wait lock/heartbeat directory")
    ap.add_argument("--timeout", type=float, default=120.0)
    ap.add_argument("--interval", type=float, default=0.02)
    ap.add_argument("--port-wait", type=float, default=3.0,
                    help="seconds to retry opening the port after the device appears")
    ap.add_argument("--max-attempts", type=int, default=3,
                    help="upper bound on send attempts in total, successful ones included (1..10)")
    ap.add_argument("--require-transition", action="store_true",
                    help="ignore a CDC device that is already present at start; wait for a new appearance")
    ap.add_argument("--port", help="explicit /dev/cu.usbmodem* path")
    ap.add_argument("--fake-ioreg", type=Path, action="append", metavar="FILE",
                    help="replay an ioreg sequence (dry run only; virtual clock)")
    args = ap.parse_args(argv)
    if not 1 <= args.max_attempts <= 10:
        print("refused: --max-attempts must be 1..10", file=sys.stderr)
        return EXIT_REFUSED
    source = None
    clock = None
    if args.fake_ioreg:
        if args.real:
            print("refused: --fake-ioreg cannot be combined with --real", file=sys.stderr)
            return EXIT_REFUSED
        source = FakeIoregSequence.from_files(args.fake_ioreg)
        clock = adfu_wait.VirtualClock()
    return run(real=args.real, g3_approved=args.g3,
               state_dir=args.state_dir or adfu_wait.default_state_dir(),
               timeout_s=args.timeout, interval_s=args.interval, port_wait_s=args.port_wait,
               max_attempts=args.max_attempts, require_transition=args.require_transition,
               port_path=args.port, source=source, clock=clock,
               out=lambda s: print(s, flush=True))


if __name__ == "__main__":
    sys.exit(main())
