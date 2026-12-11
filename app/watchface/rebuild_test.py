#!/usr/bin/env python3
"""Decode every image chunk of a face to RGBA, re-encode it from pixels (type 75 + LZ4, own encoder),
repack with a new clock_id, re-parse, and verify pixel equality.  usage: python -I rebuild_test.py SRC OUT [clock_id_hex]"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dtres
src, out = sys.argv[1], sys.argv[2]
m = dtres.parse(open(src, 'rb').read())
if len(sys.argv) > 3:
    m['clock_id'] = int(sys.argv[3], 16)
orig = {}
n = 0
for sec in ('img', 'z'):
    for i, s in enumerate(m['segs'][sec]):
        if s['kind'] != 'chunk' or dtres.chunk_hdr(s['bytes'])[0] != 75:
            continue
        im = dtres.chunk_to_image(s['bytes'])
        orig[(sec, i)] = im.tobytes()
        s['bytes'] = dtres.image_to_chunk75(im)
        n += 1
th = dtres.chunk_to_image(m['thumb']); m['thumb'] = dtres.image_to_chunk75(th)
data = dtres.pack(m)
open(out, 'wb').write(data)
m2 = dtres.parse(data)
bad = sum(1 for k, v in orig.items() if dtres.chunk_to_image(m2['segs'][k[0]][k[1]]['bytes']).tobytes() != v)
print(f"{src}: re-encoded {n} index8 chunks from pixels; pixel mismatches={bad}; "
      f"thumb ok={dtres.chunk_to_image(m2['thumb']).tobytes() == th.tobytes()}; structure "
      f"{'MATCHES' if dtres.describe(m2) == dtres.describe(dtres.parse(open(src, 'rb').read())) else 'MISMATCH'}; "
      f"clock_id=0x{m2['clock_id']:08x}; {os.path.getsize(src)} -> {len(data)} bytes")
