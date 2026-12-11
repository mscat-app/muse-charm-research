# Minimal static linker for one freestanding Thumb-2 ELF relocatable object.
# Places .text.entry first, then other .text.*, then .rodata*/.data* at BASE; applies
# R_ARM_ABS32, R_ARM_THM_CALL/JUMP24, R_ARM_THM_MOVW_ABS_NC/MOVT_ABS, R_ARM_REL32.
# External (undefined) symbols may be given with --sym name=0xADDR.
# usage: minilink.py obj.o BASE out.bin [--sym name=addr ...]  -> prints symbol map (JSON)
import sys, struct, json
from elftools.elf.elffile import ELFFile
from elftools.elf.relocation import RelocationSection

obj, BASE, out = sys.argv[1], int(sys.argv[2], 16), sys.argv[3]
ext = {}
for a in sys.argv[4:]:
    if a.startswith('--sym'):
        continue
    n, v = a.split('='); ext[n] = int(v, 16)
e = ELFFile(open(obj, 'rb'))
secs = list(e.iter_sections())
def keep(s):
    return s['sh_type'] == 'SHT_PROGBITS' and s['sh_flags'] & 2 and s['sh_size'] and not s.name.startswith('.ARM.exidx')
order = [i for i, s in enumerate(secs) if keep(s) and s.name == '.text.entry'] + \
        [i for i, s in enumerate(secs) if keep(s) and s.name.startswith('.text') and s.name != '.text.entry'] + \
        [i for i, s in enumerate(secs) if keep(s) and not s.name.startswith('.text')]
for i, s in enumerate(secs):
    if s['sh_type'] == 'SHT_NOBITS' and s['sh_size']:
        raise SystemExit('bss not supported: ' + s.name)
img = bytearray(); addr = {}
for i in order:
    s = secs[i]; al = max(s['sh_addralign'], 1)
    while len(img) % al: img.append(0)
    addr[i] = BASE + len(img); img += s.data()
symtab = e.get_section_by_name('.symtab'); syms = list(symtab.iter_symbols())
def symaddr(sym):
    if sym['st_shndx'] == 'SHN_UNDEF':
        if sym.name in ext: return ext[sym.name]
        raise SystemExit('undefined symbol ' + sym.name)
    if sym['st_shndx'] == 'SHN_ABS': return sym['st_value']
    return addr[sym['st_shndx']] + sym['st_value']
def rd16(o): return struct.unpack_from('<H', img, o)[0]
def wr16(o, v): struct.pack_into('<H', img, o, v & 0xffff)
for rs in e.iter_sections():
    if not isinstance(rs, RelocationSection) or rs['sh_info'] not in addr: continue
    tbase = addr[rs['sh_info']]
    for r in rs.iter_relocations():
        P = tbase + r['r_offset']; o = P - BASE; sym = syms[r['r_info_sym']]
        S = symaddr(sym); T = 1 if (sym['st_info']['type'] == 'STT_FUNC' and sym['st_shndx'] != 'SHN_UNDEF' and (sym['st_value'] & 1) == 0) else 0
        t = r['r_info_type']
        if t == 2:    # R_ARM_ABS32
            A = struct.unpack_from('<I', img, o)[0]; struct.pack_into('<I', img, o, (S + A) | T)
        elif t == 3:  # R_ARM_REL32
            A = struct.unpack_from('<I', img, o)[0]; struct.pack_into('<I', img, o, ((S + A) | T) - P & 0xffffffff)
        elif t in (47, 48):  # MOVW_ABS_NC / MOVT_ABS
            h1, h2 = rd16(o), rd16(o + 2)
            imm = ((h1 & 0xf) << 12) | (((h1 >> 10) & 1) << 11) | (((h2 >> 12) & 7) << 8) | (h2 & 0xff)
            A = imm - 0x10000 if imm & 0x8000 else imm
            v = ((S + A) | T) if t == 47 else ((S + A) >> 16)
            v &= 0xffff
            h1 = (h1 & 0xfbf0) | ((v >> 12) & 0xf) | (((v >> 11) & 1) << 10)
            h2 = (h2 & 0x8f00) | (((v >> 8) & 7) << 12) | (v & 0xff)
            wr16(o, h1); wr16(o + 2, h2)
        elif t in (10, 30):  # THM_CALL / THM_JUMP24
            off = (S - P - 4)
            if off & 1 == 0 and False: pass
            off &= ~1
            assert -(1 << 24) <= off < (1 << 24), 'branch out of range'
            Sb = (off >> 24) & 1; I1 = (off >> 23) & 1; I2 = (off >> 22) & 1
            J1 = (~I1 ^ Sb) & 1; J2 = (~I2 ^ Sb) & 1
            h1 = 0xf000 | (Sb << 10) | ((off >> 12) & 0x3ff)
            keepbits = rd16(o + 2) & 0xd000  # BL(0xd000)/B.W(0x9000)
            h2 = keepbits | (J1 << 13) | (J2 << 11) | ((off >> 1) & 0x7ff)
            wr16(o, h1); wr16(o + 2, h2)
        else:
            raise SystemExit(f'unsupported reloc {t} at {P:#x}')
open(out, 'wb').write(img)
m = {s.name: hex(symaddr(s) | (1 if s['st_info']['type'] == 'STT_FUNC' else 0)) for s in syms
     if s.name and s['st_info']['type'] in ('STT_FUNC', 'STT_OBJECT') and s['st_shndx'] != 'SHN_UNDEF'}
m['_size'] = hex(len(img)); m['_base'] = hex(BASE)
print(json.dumps(m, indent=1))
