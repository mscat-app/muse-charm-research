"""Talks to the watch over its USB serial channel (only in "Charging mode").

Only a fixed allow-list of harmless commands can be sent:
  always    ping (the watch answers)
  realUpan  + mass   expose the hidden system partition as a USB disk (/1:/)
  saveMenu  write the current menu to /1:/custom/menu_list.cfg
  reboot    normal restart (AT table #9 at 0x100ad078: USB CDC off, then the firmware's usual
            restart request 0x101fc206(1,0); no writes or erases; checked 2026-12-12)

Anything else (flash writes, erases, OTA, partition changes...) is refused
by this script on purpose.

Usage:
  python watch_at.py status            # which USB mode is the watch in?
  python watch_at.py ping
  python watch_at.py expose            # realUpan, then mass
  python watch_at.py savemenu
  python watch_at.py reboot
"""
import glob
import subprocess
import sys
import time

try:
    import serial          # pyserial when it is there
    if not hasattr(serial, "Serial"):
        serial = None
except ImportError:
    serial = None
import os, select, termios, fcntl

VID, PID_CHARGING, PID_MASS = 0x10D6, 0xB00A, 0xB00B
SUFFIX = bytes([0x00, 0x64, 0x00, 0x61])
ALLOWED = {"always", "realUpan", "mass", "saveMenu", "reboot"}


def usb_mode():
    out = subprocess.run(["ioreg", "-p", "IOUSB", "-l", "-w0"], capture_output=True, text=True).stdout
    pids = set()
    block = []
    for line in out.splitlines():
        block.append(line)
        if '"idProduct"' in line:
            try:
                pids.add(int(line.split("=")[1]))
            except ValueError:
                pass
    if '"idVendor" = %d' % VID not in out:
        return "none"
    if PID_CHARGING in pids:
        return "charging"
    if PID_MASS in pids:
        return "mass"
    return "other"


def find_port():
    ports = sorted(set(glob.glob("/dev/cu.usbmodem*") + glob.glob("/dev/cu.usbserial*")))
    return ports[0] if ports else None


def send(cmd, wait=1.5):
    if cmd not in ALLOWED:
        raise SystemExit(f"refused: '{cmd}' is not on the safe list")
    port = find_port()
    if not port:
        raise SystemExit("no serial port: set the watch to Charging mode and reconnect")
    msg = f"AT+WRX={cmd}".encode("ascii") + SUFFIX
    got = b""
    if serial is not None:
        with serial.Serial(port, 2000000, timeout=0.2) as s:
            s.dtr = True; s.rts = True
            s.reset_input_buffer()
            s.write(msg)
            s.flush()
            end = time.time() + wait
            while time.time() < end:
                got += s.read(256)
    else:
        # no pyserial (2026-12-16: the venv it lived in was half cleaned away): the standard library is
        # enough for a USB CDC port, where the baud rate does not matter
        fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            a = termios.tcgetattr(fd)
            a[0] = 0; a[1] = 0; a[2] = termios.CS8 | termios.CREAD | termios.CLOCAL; a[3] = 0
            a[4] = a[5] = termios.B115200
            termios.tcsetattr(fd, termios.TCSANOW, a)
            try:
                TIOCMBIS = 0x8004746c; bits = (0x002 | 0x004).to_bytes(4, "little")   # DTR | RTS
                fcntl.ioctl(fd, TIOCMBIS, bits)
            except OSError:
                pass
            termios.tcflush(fd, termios.TCIFLUSH)
            os.write(fd, msg)
            termios.tcdrain(fd)
            end = time.time() + wait
            while time.time() < end:
                r, _, _ = select.select([fd], [], [], 0.2)
                if r:
                    try:
                        got += os.read(fd, 256)
                    except (BlockingIOError, OSError):
                        break
        finally:
            os.close(fd)
    print(f"{cmd} -> {got!r}")
    return got


def main():
    what = sys.argv[1] if len(sys.argv) > 1 else "status"
    if what == "status":
        print("mode:", usb_mode(), " port:", find_port())
    elif what == "ping":
        send("always")
    elif what == "expose":
        send("realUpan", 2.5)
        send("mass", 3)
    elif what == "savemenu":
        send("saveMenu", 2.5)
    elif what == "reboot":
        try:
            send("reboot", 1.5)
        except OSError:          # the port closes as the watch restarts
            print("reboot -> port closed (the watch is restarting)")
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
