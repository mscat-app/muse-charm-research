#!/usr/bin/env python3
"""List/extract Glyphix 'CR' pkg container. usage: python -I crpkg.py PKG OUTDIR"""
import struct, sys, os
d = open(sys.argv[1], 'rb').read()
assert d[:2] == b'CR'
n = struct.unpack_from('<I', d, 4)[0]
ents = [struct.unpack_from('<4I', d, 0x20 + 16 * i) for i in range(n)]
p = 0x20 + 16 * n
out = os.path.realpath(sys.argv[2])
for h, off, size, nl in ents:
    name = d[p:p + nl].decode(); p += nl
    if name in (".", "..") or name.startswith("/"): name = "_dot_entry.bin"
    dst = os.path.realpath(os.path.join(out, name))
    assert dst.startswith(out + os.sep)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    open(dst, 'wb').write(d[off:off + size])
    print(f"{off:8d} {size:8d} {name}")
