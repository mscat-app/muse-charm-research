"""Synthesised `ioreg -p IOUSB -l -w0`-style text for tests (no real hardware data).

Run as a script to regenerate tests/fixtures/*.ioreg:
    python3 tests/ioreg_synth.py
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

FIXTURES = Path(__file__).resolve().parent / "fixtures"

# (name, class, vid, pid, locationID)
HUB = ("USB2.1 Hub", "IOUSBHostDevice", 0x05E3, 0x0610, 0x00100000)
KEYBOARD = ("Magic Keyboard", "IOUSBHostDevice", 0x05AC, 0x029C, 0x00110000)
CDC = ("USB-CDC", "IOUSBHostDevice", 0x10D6, 0xB00A, 0x00120000)
MSC = ("USB-MSC", "IOUSBHostDevice", 0x10D6, 0xB00B, 0x00120000)
ADFU = ("ADFU", "IOUSBHostDevice", 0x10D6, 0x10D6, 0x00120000)
OTHER_ACTIONS = ("Other Actions", "IOUSBHostDevice", 0x10D6, 0x10D7, 0x00130000)
# Interface nodes repeat the device IDs; the parser must not count them.
ADFU_IFACE = ("ADFU Interface", "IOUSBHostInterface", 0x10D6, 0x10D6, 0x00120000)

_node_id = [0x100000b00]


def _device_block(dev, depth: int, hex_ids: bool = False) -> List[str]:
    name, cls, vid, pid, loc = dev
    _node_id[0] += 0x11
    bar = "  " + "| " * depth
    lines = ["%s+-o %s@%08x  <class %s, id 0x%x, registered, matched, active, busy 0 (0 ms), retain 30>"
             % (bar, name, loc, cls, _node_id[0])]
    pre = bar + "|   "
    fmt = (lambda v: "0x%x" % v) if hex_ids else (lambda v: "%d" % v)
    lines += [
        pre + "{",
        pre + '  "sessionID" = 2049123456789',
        pre + '  "idProduct" = %s' % fmt(pid),
        pre + '  "iManufacturer" = 1',
        pre + '  "bDeviceClass" = 239',
        pre + '  "IOCFPlugInTypes" = {"9dc7b780-9ec0-11d4-a54f-000a27052861"="IOUSBHostFamily.kext/Contents/PlugIns/IOUSBLib.bundle"}',
        pre + '  "USB Product Name" = "%s"' % name,
        pre + '  "kUSBSerialNumberString" = "idProduct = 4310"',
        pre + '  "locationID" = %d' % loc,
        pre + '  "idVendor" = %s' % fmt(vid),
        pre + '  "USB Address" = 3',
        pre + "}",
        pre,
    ]
    return lines


def ioreg_text(devices: Sequence[tuple], hex_ids: bool = False) -> str:
    lines = [
        "+-o Root  <class IORegistryEntry, id 0x100000100, retain 28>",
        "  +-o AppleT8112USBXHCI@00000000  <class AppleT8112USBXHCI, id 0x1000002a1, registered, matched, active, busy 0 (0 ms), retain 78>",
    ]
    for d in devices:
        lines += _device_block(d, 1, hex_ids)
    lines.append("  +-o AppleT8112USBXHCI@01000000  <class AppleT8112USBXHCI, id 0x1000002b4, registered, matched, active, busy 0 (0 ms), retain 40>")
    return "\n".join(lines) + "\n"


def sequence(steps: Iterable[Tuple[Optional[Sequence[tuple]], int]]) -> str:
    """steps: (devices or None for a failed poll, repeat)."""
    out = []
    for devs, n in steps:
        if devs is None:
            out.append("#--- fail x%d" % n)
        else:
            out.append("#--- x%d" % n)
            out.append(ioreg_text(list(devs)).rstrip("\n"))
    return "\n".join(out) + "\n"


BASE = (HUB, KEYBOARD)

SEQUENCES = {
    # 1 s CDC, 1.2 s reboot gap, 8.25 s ADFU, 3 s gap, then CDC again.
    "g3_success": [(BASE + (CDC,), 20), (BASE, 24), (BASE + (ADFU,), 165), (BASE, 60), (BASE + (CDC,), 1)],
    "g3_hang": [(BASE + (CDC,), 20), (BASE, 10), (BASE + (ADFU,), 1)],
    "g3_no_adfu": [(BASE + (CDC,), 20), (BASE, 30), (BASE + (CDC,), 1)],
    "g3_no_return": [(BASE + (CDC,), 10), (BASE, 10), (BASE + (ADFU,), 100), (BASE, 1)],
    "g3_flaky_ioreg": [(BASE + (CDC,), 10), (None, 5), (BASE, 10), (BASE + (ADFU,), 100),
                       (None, 2), (BASE + (ADFU,), 10), (BASE, 20), (BASE + (MSC,), 1)],
    "crashloop": [(BASE, 30), (BASE + (CDC,), 8), (BASE, 30), (BASE + (CDC,), 8), (BASE, 30),
                  (BASE + (ADFU,), 50), (BASE, 20), (BASE + (CDC,), 1)],
    "adfu_at_start": [(BASE + (ADFU,), 30), (BASE, 20), (BASE + (CDC,), 1)],
}


def main() -> None:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    for name, steps in SEQUENCES.items():
        (FIXTURES / (name + ".ioreg")).write_text(sequence(steps), encoding="utf-8")
        print("wrote", FIXTURES / (name + ".ioreg"))


if __name__ == "__main__":
    main()
