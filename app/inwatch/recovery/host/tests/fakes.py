"""In-process fakes shared by the tests. Nothing here touches hardware."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable, List, Optional

HOST = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HOST))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import adfu_wait  # noqa: E402
from usb_ioreg import UsbDevice, parse_ioreg  # noqa: E402
import ioreg_synth as synth  # noqa: E402

FAKE_PORT_PATH = "/dev/cu.usbmodemFAKE1"


def devs(*specs) -> List[UsbDevice]:
    """Device list from ioreg_synth tuples, through the real parser."""
    return parse_ioreg(synth.ioreg_text(list(specs)))


class FakePort:
    def __init__(self, path: str, response: bytes = b"OK\r\n", on_write: Optional[Callable] = None,
                 read_raises: bool = False):
        self.path = path
        self.response = response
        self.on_write = on_write
        self.read_raises = read_raises
        self.writes: List[bytes] = []
        self.flushes = 0
        self.resets = 0
        self.closed = False

    def reset_input_buffer(self):
        self.resets += 1

    def write(self, data):
        self.writes.append(bytes(data))
        if self.on_write:
            self.on_write(bytes(data))
        return len(data)

    def flush(self):
        self.flushes += 1

    def read(self, n=256, timeout_s=0.2):
        if self.read_raises:
            raise OSError(6, "Device not configured")
        r, self.response = self.response, b""
        if not r:
            time.sleep(min(timeout_s, 0.01))
        return r

    def close(self):
        self.closed = True


class FakePortFactory:
    """Records every open; can fail the first `fail_first` opens with OSError."""

    def __init__(self, fail_first: int = 0, **port_kwargs):
        self.fail_first = fail_first
        self.port_kwargs = port_kwargs
        self.opened: List[str] = []
        self.ports: List[FakePort] = []

    def __call__(self, path: str) -> FakePort:
        self.opened.append(path)
        if self.fail_first > 0:
            self.fail_first -= 1
            raise OSError(16, "Resource busy")
        p = FakePort(path, **self.port_kwargs)
        self.ports.append(p)
        return p

    @property
    def all_writes(self) -> List[bytes]:
        return [w for p in self.ports for w in p.writes]


def never_called(*a, **k):
    raise AssertionError("must not be called in this test")


class FakeWaiter:
    """Holds the real waiter lock and writes a heartbeat, like an armed adfu_wait.

    Fields can be overridden to simulate stale/unarmed/foreign waiters.
    """

    def __init__(self, state_dir: Path, hold_lock: bool = True, write_heartbeat: bool = True, **fields):
        self.state_dir = Path(state_dir)
        self.hold_lock = hold_lock
        self.write_heartbeat = write_heartbeat
        self.fields = fields
        self._lock = adfu_wait.WaiterLock(self.state_dir)

    def heartbeat(self, **more):
        now = time.time()
        hb = {
            "tool": "adfu_wait", "pid": os.getpid(), "source": "ioreg", "virtual_clock": False,
            "state": "armed", "adfu_seen": False, "polls": 10, "failed_polls": 0,
            "interval_s": 0.05, "started_wall": now - 1, "heartbeat_wall": now,
            "deadline_wall": now + 60, "log_path": None,
        }
        hb.update(self.fields)
        hb.update(more)
        adfu_wait._atomic_write_json(self.state_dir / adfu_wait.HEARTBEAT_NAME, hb)

    def __enter__(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        if self.hold_lock:
            self._lock.acquire()
        if self.write_heartbeat:
            self.heartbeat()
        return self

    def __exit__(self, *exc):
        self._lock.release()
        return False


class TempDir:
    def __enter__(self) -> Path:
        self.path = Path(tempfile.mkdtemp(prefix="dt_recovery_test_"))
        return self.path

    def __exit__(self, *exc):
        shutil.rmtree(self.path, ignore_errors=True)
        return False


class ScriptedSource:
    """Device source driven by a list of (devices, count) items; last item repeats."""

    name = "scripted"

    def __init__(self, items):
        self.items = list(items)
        self.calls = 0
        self._i = 0
        self._left = self.items[0][1]

    def __call__(self):
        self.calls += 1
        d, _ = self.items[self._i]
        self._left -= 1
        if self._left <= 0 and self._i < len(self.items) - 1:
            self._i += 1
            self._left = self.items[self._i][1]
        return None if d is None else list(d)
