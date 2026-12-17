#!/usr/bin/env python3
"""The ONLY AT sender for the recovery work (a private note section 1 item 6c).

It can emit exactly five frames, chosen by their full exact string:

    AT+WRX=always     ping
    AT+WRX=mass       switch USB to mass storage
    AT+WRX=realUpan   expose the full FAT LUN size
    AT+WRX=saveMenu   write the menu config file
    AT+WRX=adfu       reboot into ROM ADFU   (G3 only; extra gates below)

Anything else is refused before any port is touched: no prefixes, no extra
fields, no whitespace or case variants, nothing containing ','. The firmware
dispatcher matches by prefix (strncmp with the table entry's length), so any
extra byte we let through could select a different, destructive entry or be
parsed as an argument. See README.md.

Wire format (same as tools/watch_at.py, re-implemented here on purpose):
    ASCII command + bytes 00 64 00 61

Default is a dry run that only prints the frame. `--real` is needed to open
the CDC port (10d6:b00a must be present, exactly one /dev/cu.usbmodem* or an
explicit --port).

`AT+WRX=adfu` additionally needs --i-have-user-approval-for-G3 AND an armed
adfu_wait.py (lock held, fresh heartbeat, real ioreg source when --real).
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from types import MappingProxyType
from typing import Callable, List, Optional

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import adfu_wait  # noqa: E402
from usb_ioreg import IoregSource, summarize_actions  # noqa: E402

# ---------------------------------------------------------------- frozen allow-list

_ALLOWED_ORDER = (
    "AT+WRX=always",
    "AT+WRX=mass",
    "AT+WRX=realUpan",
    "AT+WRX=saveMenu",
    "AT+WRX=adfu",
)
ALLOWED = frozenset(_ALLOWED_ORDER)
G3_COMMAND = "AT+WRX=adfu"
NEEDS_G3 = frozenset({G3_COMMAND})
SUFFIX = b"\x00\x64\x00\x61"
_PRINTABLE = frozenset(chr(c) for c in range(0x21, 0x7F))  # visible ASCII, no space
FRAMES = MappingProxyType({c: c.encode("ascii") + SUFFIX for c in _ALLOWED_ORDER})
_FRAME_SET = frozenset(FRAMES.values())

G3_FLAG = "--i-have-user-approval-for-G3"

EXIT_OK = 0
EXIT_REFUSED = 2
EXIT_IO = 3


class Refused(Exception):
    """Raised for every rejected command or failed safety gate. Nothing was sent."""


def validate(cmd) -> str:
    """Return cmd if it is exactly one allow-listed string, else raise Refused."""
    if type(cmd) is not str:  # rejects bytes, None, and str subclasses with odd __eq__/__hash__
        raise Refused("command must be a plain str, got %s" % type(cmd).__name__)
    if cmd not in ALLOWED:
        raise Refused("not on the allow-list: %r" % (cmd,))
    # Defence in depth; the allow-list already implies all of this.
    if "," in cmd or not cmd.isascii() or any(ch not in _PRINTABLE for ch in cmd):
        raise Refused("illegal character in %r" % (cmd,))
    return cmd


def encode(cmd) -> bytes:
    """Wire bytes for an allow-listed command."""
    cmd = validate(cmd)
    frame = FRAMES[cmd]
    if frame != cmd.encode("ascii") + SUFFIX or frame not in _FRAME_SET:
        raise Refused("internal frame table mismatch")
    return bytes(frame)


def guarded_write(port, frame: bytes) -> None:
    """The single place that writes to a port: one whole, pre-computed frame."""
    if type(frame) is not bytes or frame not in _FRAME_SET:
        raise Refused("refusing to write a frame that is not pre-computed")
    n = port.write(frame)
    if n is not None and n != len(frame):
        raise IOError("short write: %r of %d bytes" % (n, len(frame)))
    port.flush()


def gate_g3(approved: bool, state_dir: Path, *, require_real_source: bool,
            check: Callable = adfu_wait.check_waiter) -> str:
    """Approval flag + armed waiter, or Refused."""
    if not approved:
        raise Refused("AT+WRX=adfu needs %s (owner go-ahead for step G3)" % G3_FLAG)
    ok, reason = check(state_dir, require_real_source=require_real_source)
    if not ok:
        raise Refused("AT+WRX=adfu needs an armed adfu_wait.py first: %s" % reason)
    return reason


def preflight_cdc(source) -> None:
    """Real path only: exactly one 10d6:b00a, no ADFU and no MSC device present."""
    devs = source()
    if devs is None:
        raise Refused("ioreg failed; cannot confirm the watch is in CDC (charging) mode")
    c = summarize_actions(devs)
    if c["adfu"]:
        raise Refused("an ADFU device is already present; not sending AT")
    if c["msc"]:
        raise Refused("10d6:b00b (mass storage) present; AT port is not available in this mode")
    if c["cdc"] != 1:
        raise Refused("need exactly one 10d6:b00a device, found %d" % c["cdc"])


def resolve_port(port_path: Optional[str], lister: Callable[[], List[str]]) -> str:
    from serial_io import PORT_RE
    if port_path is not None:
        if not PORT_RE.match(port_path):
            raise Refused("--port must look like /dev/cu.usbmodem*, got %r" % port_path)
        return port_path
    ports = lister()
    if len(ports) != 1:
        raise Refused("need exactly one /dev/cu.usbmodem* port (found %d: %s); use --port" % (
            len(ports), ", ".join(ports) or "none"))
    return ports[0]


def send(cmd, *, real: bool = False, port_path: Optional[str] = None,
         state_dir: Optional[Path] = None, g3_approved: bool = False, wait_s: float = 1.5,
         source=None, port_factory=None, port_lister=None, check=adfu_wait.check_waiter,
         out: Callable[[str], None] = print) -> bytes:
    """Validate, gate and (only with real=True) send one command. Returns the response bytes.

    The source / port_factory / port_lister / check hooks exist for tests; when
    left as None on the real path they default to ioreg, the real serial port
    and the real waiter check.
    """
    frame = encode(cmd)
    state_dir = Path(state_dir) if state_dir else adfu_wait.default_state_dir()
    if cmd in NEEDS_G3:
        out("gate: %s" % gate_g3(g3_approved, state_dir, require_real_source=real, check=check))
    if not real:
        out("DRY RUN: would send %r as %s to %s" % (cmd, frame.hex(" "), port_path or "<auto>"))
        return b""

    if source is None:
        source = IoregSource()
    if port_lister is None:
        from serial_io import list_cdc_ports
        port_lister = list_cdc_ports
    if port_factory is None:
        from serial_io import open_real_port
        port_factory = open_real_port

    preflight_cdc(source)
    path = resolve_port(port_path, port_lister)
    if cmd in NEEDS_G3:  # re-check right before the port is opened
        gate_g3(g3_approved, state_dir, require_real_source=True, check=check)
    port = port_factory(path)
    got = b""
    try:
        port.reset_input_buffer()
        guarded_write(port, frame)
        out("sent %r (%s) to %s" % (cmd, frame.hex(" "), path))
        end = time.monotonic() + wait_s
        while time.monotonic() < end:
            try:
                chunk = port.read(256, 0.1)
            except OSError as e:  # expected for adfu: the CDC interface goes away
                out("port closed after send: %s" % e)
                break
            got += chunk
    finally:
        try:
            port.close()
        except OSError:
            pass
    out("response: %r" % got)
    return got


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                 allow_abbrev=False)
    ap.add_argument("command", nargs="?", help="one exact allow-listed string, e.g. AT+WRX=always")
    ap.add_argument("--real", action="store_true", help="really open the serial port and send")
    ap.add_argument("--port", help="explicit /dev/cu.usbmodem* path (default: the only one present)")
    ap.add_argument("--wait", type=float, default=1.5, help="seconds to read the reply (default 1.5)")
    ap.add_argument("--state-dir", type=Path, default=None, help="adfu_wait lock/heartbeat directory")
    ap.add_argument(G3_FLAG, dest="g3", action="store_true",
                    help="user approved step G3 (needed for AT+WRX=adfu only)")
    ap.add_argument("--list", action="store_true", help="print the allow-list and frames, then exit")
    ap.add_argument("--check-waiter", action="store_true",
                    help="exit 0 if an armed adfu_wait is running, else 2")
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    state_dir = args.state_dir or adfu_wait.default_state_dir()
    if args.list:
        for c in _ALLOWED_ORDER:
            print("%-18s %s%s" % (c, FRAMES[c].hex(" "), "   (G3 gated)" if c in NEEDS_G3 else ""))
        return EXIT_OK
    if args.check_waiter:
        ok, reason = adfu_wait.check_waiter(state_dir, require_real_source=args.real)
        print(("OK: " if ok else "NOT ARMED: ") + reason)
        return EXIT_OK if ok else EXIT_REFUSED
    if args.command is None:
        print("refused: no command given (see --list)", file=sys.stderr)
        return EXIT_REFUSED
    try:
        send(args.command, real=args.real, port_path=args.port, state_dir=state_dir,
             g3_approved=args.g3, wait_s=args.wait)
    except Refused as e:
        print("refused: %s" % e, file=sys.stderr)
        return EXIT_REFUSED
    except (OSError, ValueError, TimeoutError) as e:
        print("I/O error: %s" % e, file=sys.stderr)
        return EXIT_IO
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
