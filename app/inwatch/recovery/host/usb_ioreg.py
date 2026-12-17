"""Read-only USB presence detection on macOS through the I/O Registry.

Everything here only *lists* what macOS already knows about attached USB
devices by running `ioreg -p IOUSB -l -w0` (or by reading recorded/synthesised
ioreg text for tests). Nothing in this module opens, claims or talks to a USB
device: no USB library, no IOKit user client, no serial port.

Device IDs used by the recovery work (see a private note section 0.3):
  10d6:10d6  ROM ADFU (BROM USB descriptor)
  10d6:b00a  app firmware, USB CDC ("charging mode", AT port)
  10d6:b00b  app firmware, USB mass storage
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, List, Optional, Sequence, Tuple

VID_ACTIONS = 0x10D6
PID_ADFU = 0x10D6
PID_CDC = 0xB00A
PID_MSC = 0xB00B
# Other PIDs that the public actions-adfu host tool also treats as ROM ADFU.
# Not expected on this unit; reported if seen so nothing is missed.
ADFU_ALT_PIDS = (0xFF76, 0xFE02)
ADFU_PIDS = (PID_ADFU,) + ADFU_ALT_PIDS
APP_PIDS = (PID_CDC, PID_MSC)

IOREG_CMD = ("ioreg", "-p", "IOUSB", "-l", "-w0")


@dataclass(frozen=True)
class UsbDevice:
    vid: int
    pid: int
    name: str = ""
    location_id: Optional[int] = None
    node_class: str = ""

    @property
    def key(self) -> str:
        return "%04x:%04x" % (self.vid, self.pid)

    @property
    def is_actions(self) -> bool:
        return self.vid == VID_ACTIONS

    @property
    def is_adfu(self) -> bool:
        return self.vid == VID_ACTIONS and self.pid in ADFU_PIDS

    @property
    def is_cdc(self) -> bool:
        return self.vid == VID_ACTIONS and self.pid == PID_CDC

    @property
    def is_msc(self) -> bool:
        return self.vid == VID_ACTIONS and self.pid == PID_MSC

    @property
    def is_app(self) -> bool:
        return self.vid == VID_ACTIONS and self.pid in APP_PIDS

    def to_json(self) -> dict:
        d = {"id": self.key, "name": self.name}
        if self.location_id is not None:
            d["locationID"] = "0x%08x" % self.location_id
        return d


# "+-o Name@14200000  <class IOUSBHostDevice, id 0x..., registered, ...>"
_NODE_RE = re.compile(r"\+-o (?P<name>.*?)\s+<class (?P<cls>[^,>]+)")
# '  |   "idVendor" = 4310'
_PROP_RE = re.compile(r'^[\s|]*"(?P<key>[^"]+)" = (?P<val>.*?)\s*$')


def _parse_int(text: str) -> Optional[int]:
    text = text.strip()
    try:
        return int(text, 0)
    except ValueError:
        # ioreg normally prints decimal; tolerate a leading '+' or stray quotes.
        text = text.strip('"').lstrip("+")
        try:
            return int(text, 0)
        except ValueError:
            return None


def _strip_quotes(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        return text[1:-1]
    return text


def parse_ioreg(text: str) -> List[UsbDevice]:
    """Parse `ioreg -p IOUSB -l -w0` output into a list of USB devices.

    A node counts as a device when it carries both idVendor and idProduct and
    its class is not an interface class (interfaces repeat the device IDs).
    Unknown or malformed lines are ignored.
    """
    devices: List[UsbDevice] = []
    cur_name = ""
    cur_cls = ""
    props: dict = {}

    def flush() -> None:
        if "idVendor" in props and "idProduct" in props and "Interface" not in cur_cls:
            vid = _parse_int(props["idVendor"])
            pid = _parse_int(props["idProduct"])
            if vid is not None and pid is not None and 0 <= vid <= 0xFFFF and 0 <= pid <= 0xFFFF:
                name = _strip_quotes(props.get("USB Product Name", "")) or cur_name.split("@")[0]
                loc = _parse_int(props["locationID"]) if "locationID" in props else None
                devices.append(UsbDevice(vid, pid, name, loc, cur_cls))

    for line in text.splitlines():
        m = _NODE_RE.search(line)
        if m:
            flush()
            cur_name = m.group("name").strip()
            cur_cls = m.group("cls").strip()
            props = {}
            continue
        p = _PROP_RE.match(line)
        if p and p.group("key") not in props:
            props[p.group("key")] = p.group("val")
    flush()
    return devices


# A "source" is a zero-argument callable returning the current device list,
# or None when the snapshot could not be taken (ioreg failed).
Source = Callable[[], Optional[List[UsbDevice]]]


class IoregSource:
    """Real, read-only source: runs ioreg once per call."""

    name = "ioreg"

    def __init__(self, timeout_s: float = 2.0, runner=subprocess.run):
        self.timeout_s = timeout_s
        self._run = runner

    def __call__(self) -> Optional[List[UsbDevice]]:
        try:
            r = self._run(list(IOREG_CMD), capture_output=True, text=True,
                          timeout=self.timeout_s, check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        if r.returncode != 0:
            return None
        return parse_ioreg(r.stdout)


_SEP_RE = re.compile(r"^#---(?P<fail>\s+fail)?(?:\s+x(?P<n>\d+))?\s*$")


def parse_fake_sequence(text: str) -> List[Tuple[Optional[str], int]]:
    """Split a fake-ioreg sequence file into (snapshot_text_or_None, repeat) items.

    Format: snapshots are separated by lines of the form
        #---            one poll
        #--- x40        this snapshot is returned for 40 consecutive polls
        #--- fail x3    3 polls where ioreg "fails" (snapshot text ignored)
    Text before the first separator (if not blank) is one extra snapshot.
    An empty snapshot means "no USB devices".
    """
    items: List[Tuple[Optional[str], int]] = []
    buf: List[str] = []
    cur: Optional[Tuple[bool, int]] = None  # (fail, repeat) of the open snapshot

    def close() -> None:
        body = "\n".join(buf)
        if cur is None:
            if body.strip():
                items.append((body, 1))
        else:
            fail, n = cur
            items.append((None if fail else body, n))

    for line in text.splitlines():
        m = _SEP_RE.match(line)
        if m:
            close()
            buf = []
            cur = (bool(m.group("fail")), int(m.group("n") or 1))
        else:
            buf.append(line)
    close()
    return [it for it in items if it[1] > 0]


class FakeIoregSequence:
    """Test source: replays snapshots from text; the last one repeats forever."""

    name = "fake"

    def __init__(self, items: Sequence[Tuple[Optional[str], int]]):
        if not items:
            items = [("", 1)]
        self._items = list(items)
        self._idx = 0
        self._left = self._items[0][1]
        self.calls = 0

    @classmethod
    def from_files(cls, paths: Iterable[Path]) -> "FakeIoregSequence":
        items: List[Tuple[Optional[str], int]] = []
        for p in paths:
            items.extend(parse_fake_sequence(Path(p).read_text(encoding="utf-8")))
        return cls(items)

    @classmethod
    def from_text(cls, text: str) -> "FakeIoregSequence":
        return cls(parse_fake_sequence(text))

    def __call__(self) -> Optional[List[UsbDevice]]:
        self.calls += 1
        body, _ = self._items[self._idx]
        self._left -= 1
        if self._left <= 0 and self._idx < len(self._items) - 1:
            self._idx += 1
            self._left = self._items[self._idx][1]
        if body is None:
            return None
        return parse_ioreg(body)


def summarize_actions(devices: Sequence[UsbDevice]) -> dict:
    """Counts of the Actions (10d6) devices that matter for recovery."""
    return {
        "adfu": sum(1 for d in devices if d.is_adfu),
        "cdc": sum(1 for d in devices if d.is_cdc),
        "msc": sum(1 for d in devices if d.is_msc),
        "other_actions": sum(1 for d in devices if d.is_actions and not (d.is_adfu or d.is_app)),
    }
