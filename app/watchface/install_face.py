"""Experimental: put a home-made face (Clock<ID>_res) on the watch over USB.

What downloaded faces look like on the watch (firmware strings + backup):
  /1:/res/Clock<ID>_res      the face file          (ID 50000..65534)
  /1:/data/g_clock_ids       the face carousel: 500 little-endian u32 slots,
                             used ones first, e.g. 0x8009122c = built-in 4652;
                             a custom face is 0x0009<ID> (bit 31 clear)

This tool, with the watch's hidden partition already exposed as a USB disk
(tools/watch_at.py expose, then it mounts as "NO NAME"):
  install  copies res/Clock<ID>_res, saves a dated copy of g_clock_ids next to
           this project, then adds the id to the carousel (before the photo face)
  restore  puts the saved g_clock_ids back and removes res/Clock<ID>_res
  status   shows the carousel

Untested on the real watch: the firmware may keep the list in memory and
write it back, so restart the watch after installing. Back up first.

  python -I install_face.py install <volume> <Clock<ID>_res file>
  python -I install_face.py restore <volume> <ID>
  python -I install_face.py status  <volume>
"""
import datetime
import os
import shutil
import struct
import sys

SLOTS = 500
PHOTO_FACE = 0x8009FFFF
BACKUPS = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                       "backup", "g_clock_ids")


def read_ids(vol):
    d = open(os.path.join(vol, "data", "g_clock_ids"), "rb").read()
    if len(d) != SLOTS * 4:
        raise SystemExit(f"unexpected g_clock_ids size {len(d)}")
    return [v for v in struct.unpack(f"<{SLOTS}I", d) if v]


def write_ids(vol, ids):
    ids = (ids + [0] * SLOTS)[:SLOTS]
    p = os.path.join(vol, "data", "g_clock_ids")
    with open(p, "wb") as f:
        f.write(struct.pack(f"<{SLOTS}I", *ids))
        f.flush(); os.fsync(f.fileno())


def show(ids):
    for v in ids:
        kind = "photo" if v == PHOTO_FACE else ("built-in" if v >> 31 else "custom")
        print(f"  0x{v:08x}  {v & 0xFFFF:5d}  {kind}")


def main():
    cmd, vol = sys.argv[1], sys.argv[2]
    if not os.path.isdir(os.path.join(vol, "data")) or not os.path.isdir(os.path.join(vol, "gui")):
        raise SystemExit(f"{vol} does not look like the watch's hidden partition")
    ids = read_ids(vol)
    if cmd == "status":
        show(ids)
        return
    if cmd == "install":
        src = sys.argv[3]
        name = os.path.basename(src)
        base = int(name.replace("Clock", "").replace("_res", ""))
        data = open(src, "rb").read()
        cid = struct.unpack_from(">I", data, 8)[0]
        if data[:8] != b"Sb@*O2GG" or cid != (0x09 << 16 | base):
            raise SystemExit("not a 368x448 custom face file matching its name")
        os.makedirs(BACKUPS, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        shutil.copy2(os.path.join(vol, "data", "g_clock_ids"), os.path.join(BACKUPS, f"g_clock_ids_{stamp}"))
        dst = os.path.join(vol, "res", name)
        shutil.copyfile(src, dst)
        if open(dst, "rb").read() != data:
            raise SystemExit("copy did not verify")
        if cid not in ids:
            at = ids.index(PHOTO_FACE) if PHOTO_FACE in ids else len(ids)
            ids.insert(at, cid)
            write_ids(vol, ids)
        print(f"installed {name}; saved the old list as g_clock_ids_{stamp}")
        show(read_ids(vol))
    elif cmd == "restore":
        base = int(sys.argv[3])
        saved = sorted(f for f in os.listdir(BACKUPS) if f.startswith("g_clock_ids_"))
        if not saved:
            raise SystemExit("no saved list")
        shutil.copyfile(os.path.join(BACKUPS, saved[0]), os.path.join(vol, "data", "g_clock_ids"))
        p = os.path.join(vol, "res", f"Clock{base}_res")
        if os.path.exists(p):
            os.remove(p)
        print(f"restored {saved[0]}")
        show(read_ids(vol))


if __name__ == "__main__":
    main()
