"""Serial port backends for the recovery host scripts.

Only used on the real-device path (`--real`). Tests use an in-process fake
port object or a pseudo-terminal pair created with os.openpty(); they never
open a device node.

Port objects implement: reset_input_buffer(), write(bytes) -> int, flush(),
read(n, timeout_s) -> bytes, close().
"""
from __future__ import annotations

import glob
import os
import re
import select
import time
from typing import Callable, List, Optional

# macOS names for USB CDC ACM ports. Only cu.* (call-out) nodes are used, so
# opening never blocks on carrier detect.
PORT_GLOB = "/dev/cu.usbmodem*"
# \Z, not $: "$" would also accept a trailing newline.
PORT_RE = re.compile(r"\A/dev/cu\.usbmodem[A-Za-z0-9_-][A-Za-z0-9_.-]*\Z")


def list_cdc_ports() -> List[str]:
    """List candidate port names. This only reads directory entries; nothing is opened."""
    return sorted(p for p in glob.glob(PORT_GLOB) if PORT_RE.match(p))


def _wait_output_queue(outq: Callable[[], Optional[int]], timeout_s: float, notes: List[str]) -> None:
    """Poll a non-blocking "bytes still queued for output" query until 0 or timeout_s."""
    deadline = time.monotonic() + timeout_s
    while True:
        n = outq()
        if n is None:
            notes.append("output queue size unavailable; waited 50 ms instead of draining")
            time.sleep(0.05)
            return
        if n <= 0:
            return
        if time.monotonic() >= deadline:
            notes.append("%d bytes still queued after %.1f s" % (n, timeout_s))
            return
        time.sleep(0.01)


class TermiosPort:
    """Minimal raw serial port on top of the standard library (termios/os).

    The watch side is USB CDC ACM, so the line speed is not significant; the
    port is put into raw 8N1 mode and DTR/RTS are asserted (best effort), which
    matches what the existing tool does through pyserial.
    """

    def __init__(self, path: Optional[str] = None, fd: Optional[int] = None):
        import termios  # lazy: real-device path only
        import tty

        self._termios = termios
        self.path = path
        self.notes: List[str] = []
        if fd is None:
            if path is None or not PORT_RE.match(path):
                raise ValueError("refusing to open %r: not a /dev/cu.usbmodem* path" % (path,))
            fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        self.fd = fd
        try:
            tty.setraw(fd)
            attrs = termios.tcgetattr(fd)
            attrs[2] |= termios.CLOCAL | termios.CREAD
            speed = getattr(termios, "B115200", None)
            if speed is not None:
                attrs[4] = speed
                attrs[5] = speed
            termios.tcsetattr(fd, termios.TCSANOW, attrs)
        except termios.error as e:
            self.notes.append("termios setup: %s" % e)
        self._assert_modem_lines()

    def _assert_modem_lines(self) -> None:
        t = self._termios
        if not all(hasattr(t, n) for n in ("TIOCMBIS", "TIOCM_DTR", "TIOCM_RTS")):
            self.notes.append("DTR/RTS ioctl not available")
            return
        import fcntl
        import struct
        try:
            fcntl.ioctl(self.fd, t.TIOCMBIS, struct.pack("I", t.TIOCM_DTR | t.TIOCM_RTS))
        except OSError as e:
            self.notes.append("DTR/RTS ioctl: %s" % e)

    def reset_input_buffer(self) -> None:
        try:
            self._termios.tcflush(self.fd, self._termios.TCIFLUSH)
        except self._termios.error as e:
            self.notes.append("tcflush: %s" % e)

    def write(self, data: bytes) -> int:
        view = memoryview(bytes(data))
        sent = 0
        deadline = time.monotonic() + 2.0
        while sent < len(view):
            if time.monotonic() > deadline:
                raise TimeoutError("serial write timed out after %d/%d bytes" % (sent, len(view)))
            _, w, _ = select.select([], [self.fd], [], 0.1)
            if not w:
                continue
            try:
                sent += os.write(self.fd, view[sent:])
            except BlockingIOError:
                continue
        return sent

    def flush(self, timeout_s: float = 2.0) -> None:
        # Wait (bounded) until the kernel output queue is empty.
        #
        # termios.tcdrain() is NOT used: on Python 3.9 it blocks while holding
        # the GIL, so a helper-thread "timeout" cannot work and a peer that
        # stops reading (or a pty nobody reads yet) freezes the whole process.
        # TIOCOUTQ is a non-blocking query; we poll it with short sleeps.
        _wait_output_queue(lambda: self._outq(), timeout_s, self.notes)

    def _outq(self) -> Optional[int]:
        req = getattr(self._termios, "TIOCOUTQ", None)
        if req is None:
            return None
        import fcntl
        import struct
        try:
            buf = fcntl.ioctl(self.fd, req, struct.pack("i", 0))
        except OSError:
            return None
        return struct.unpack("i", buf)[0]

    def read(self, n: int = 256, timeout_s: float = 0.2) -> bytes:
        r, _, _ = select.select([self.fd], [], [], timeout_s)
        if not r:
            return b""
        try:
            return os.read(self.fd, n)
        except BlockingIOError:
            return b""

    def close(self) -> None:
        if self.fd is not None:
            try:
                os.close(self.fd)
            finally:
                self.fd = None


class _PySerialPort:
    """Adapter so a pyserial port looks like TermiosPort (only if pyserial is installed)."""

    def __init__(self, path: str):
        import serial  # lazy; optional

        if not PORT_RE.match(path):
            raise ValueError("refusing to open %r: not a /dev/cu.usbmodem* path" % (path,))
        self._s = serial.Serial(path, 2000000, timeout=0.2)
        self._s.dtr = True
        self._s.rts = True
        self.notes: List[str] = ["backend: pyserial"]

    def reset_input_buffer(self) -> None:
        self._s.reset_input_buffer()

    def write(self, data: bytes) -> int:
        return self._s.write(data)

    def flush(self, timeout_s: float = 2.0) -> None:
        # pyserial's flush() is tcdrain() (unbounded); poll out_waiting instead.
        def outq() -> Optional[int]:
            try:
                return int(self._s.out_waiting)
            except (OSError, AttributeError, ValueError):
                return None
        _wait_output_queue(outq, timeout_s, self.notes)

    def read(self, n: int = 256, timeout_s: float = 0.2) -> bytes:
        self._s.timeout = timeout_s
        return self._s.read(n)

    def close(self) -> None:
        self._s.close()


def open_real_port(path: str):
    """Open a real port: pyserial if importable, else the stdlib termios backend."""
    try:
        import serial  # noqa: F401
    except ImportError:
        return TermiosPort(path)
    return _PySerialPort(path)


PortFactory = Callable[[str], object]
PortLister = Callable[[], List[str]]
