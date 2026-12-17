"""Add (or replace) files in a Glyphix .pkg ("CR" archive).

Layout (worked out 2026-12-14 from the store's translate 1.2.6 pkg, checked by a byte-exact round trip):
  0x00  "CR\\0\\0"
  0x04  u32 LE  file count n
  0x08  24 zero bytes
  0x20  n entries of 16 bytes: u32 fnv1a32(name), u32 data offset, u32 size, u32 name length,
        sorted by the hash
  then  the names, in entry order, no terminators
  then  the file data, in entry order. Store pkgs have no padding; gx build pads every data offset
        and the file end to 32 bytes with zeros. The padding of the input pkg is kept.

gx build leaves out non-image files under assets/ (e.g. assets/server.jsc, the phone-side script that
@system.server starts in WearPro), so they are added afterwards with this tool.

  python3 pkg_add.py IN.pkg OUT.pkg NAME=PATH [NAME=PATH ...]
  python3 pkg_add.py --list IN.pkg
  python3 pkg_add.py --roundtrip IN.pkg      (rebuilds IN unchanged and checks the bytes match)
"""
import struct
import sys

MAGIC = b"CR\x00\x00"


def fnv1a32(data: bytes) -> int:
    h = 0x811C9DC5
    for c in data:
        h = ((h ^ c) * 0x01000193) & 0xFFFFFFFF
    return h


def detect_align(b: bytes) -> int:
    n = struct.unpack_from("<I", b, 4)[0]
    offs = [struct.unpack_from("<4I", b, 0x20 + 16 * i)[1] for i in range(n)]
    return 32 if offs and all(o % 32 == 0 for o in offs) and len(b) % 32 == 0 else 1


def read_pkg(b: bytes) -> dict:
    if b[:4] != MAGIC:
        raise ValueError("not a CR pkg")
    n = struct.unpack_from("<I", b, 4)[0]
    ents = [struct.unpack_from("<4I", b, 0x20 + 16 * i) for i in range(n)]
    off = 0x20 + 16 * n
    files = {}
    for h, doff, size, nlen in ents:
        name = b[off:off + nlen].decode("utf-8")
        off += nlen
        if fnv1a32(name.encode("utf-8")) != h:
            raise ValueError(f"hash mismatch for {name}")
        files[name] = b[doff:doff + size]
    return files


def write_pkg(files: dict, align: int = 1) -> bytes:
    items = sorted(((fnv1a32(k.encode("utf-8")), k, v) for k, v in files.items()), key=lambda t: t[0])
    if len({h for h, _, _ in items}) != len(items):
        raise ValueError("two names share a hash")
    up = lambda x: (x + align - 1) // align * align
    n = len(items)
    names = b"".join(k.encode("utf-8") for _, k, _ in items)
    head = bytearray(MAGIC + struct.pack("<I", n) + b"\x00" * 24)
    off = up(0x20 + 16 * n + len(names))
    body = bytearray()
    for h, k, v in items:
        head += struct.pack("<4I", h, off, len(v), len(k.encode("utf-8")))
        body += v + b"\x00" * (up(off + len(v)) - off - len(v))
        off = up(off + len(v))
    pre = bytes(head) + names
    return pre + b"\x00" * (up(len(pre)) - len(pre)) + bytes(body)


def main(argv: list) -> int:
    if argv[:1] == ["--list"]:
        for k, v in sorted(read_pkg(open(argv[1], "rb").read()).items()):
            print(f"{len(v):8d}  {k}")
        return 0
    if argv[:1] == ["--roundtrip"]:
        b = open(argv[1], "rb").read()
        same = write_pkg(read_pkg(b), detect_align(b)) == b
        print("round trip: " + ("byte-exact" if same else "DIFFERENT"))
        return 0 if same else 1
    src, dst, adds = argv[0], argv[1], argv[2:]
    raw = open(src, "rb").read()
    files, align = read_pkg(raw), detect_align(raw)
    for a in adds:
        name, path = a.split("=", 1)
        files[name] = open(path, "rb").read()
        print(f"added {name} ({len(files[name])} bytes)")
    out = write_pkg(files, align)
    if read_pkg(out) != files:
        raise SystemExit("re-read check failed")
    with open(dst, "wb") as f:
        f.write(out)
    print(f"wrote {dst} ({len(out)} bytes, {len(files)} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
