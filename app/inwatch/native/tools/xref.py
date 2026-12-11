# Find code references to absolute VAs in app.bin (base 0x10000000): 32-bit literal words (pc-relative pools)
# and MOVW/MOVT pairs (any register, within 16 instrs). usage: xref.py app.bin VA [VA...]
import sys, struct
from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS, CS_MODE_V8
BASE = 0x10000000
d = open(sys.argv[1], 'rb').read()
targets = [int(a, 16) for a in sys.argv[2:]]
for t in targets:
    lits = [BASE + o for o in range(0, len(d) - 3, 4) if struct.unpack_from('<I', d, o)[0] == t]
    print(f'{t:#x}: literal words at {[hex(x) for x in lits[:20]]}')
# MOVW/MOVT raw scan
def movw_imm(h1, h2):
    i = (h1 >> 10) & 1; imm4 = h1 & 0xf; imm3 = (h2 >> 12) & 7; imm8 = h2 & 0xff
    return (imm4 << 12) | (i << 11) | (imm3 << 8) | imm8, (h2 >> 8) & 0xf
lo = {}
for o in range(0, len(d) - 3, 2):
    h1, h2 = struct.unpack_from('<HH', d, o)
    if (h1 & 0xfbf0) == 0xf240 and not (h2 & 0x8000):  # MOVW
        v, rd = movw_imm(h1, h2); lo[rd] = (v, o)
    elif (h1 & 0xfbf0) == 0xf2c0 and not (h2 & 0x8000):  # MOVT
        v, rd = movw_imm(h1, h2)
        if rd in lo and o - lo[rd][1] < 64:
            full = (v << 16) | lo[rd][0]
            if full in targets: print(f'{full:#x}: movw/movt at {BASE+lo[rd][1]:#x}')
