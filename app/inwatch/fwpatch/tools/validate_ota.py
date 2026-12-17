#!/usr/bin/env python3
"""Independent offline validator for a patched DT Ultra 4 Pro OTA (fw 1.77.1 C191 D2).

It shares NO code with the builder (fwpatch.py / otalib.py): every container, checksum and header
rule is re-implemented here from the format notes, and the result is compared with the stock OTA.
It reads two files and writes nothing (unless --dump-app is given). It never talks to a device.

  validate_ota.py --stock ota_C191_D2_V1_77_1.bin --patched patched.bin [--dump-app app.bin]
  validate_ota.py --stock ota_C191_D2_V1_77_1.bin --patched rollback.bin --rollback
      the rollback package: stock content, mbrec/param left out. Requires TEMP (app.bin + sdfs.bin)
      and every other included partition to be byte-identical to stock, and every stock partition
      except BOOT/SYS_PARAM to be present.
  validate_ota.py --stock ota_C191_D2_V1_77_1.bin --patched temp1.bin --temp-only --expect stock|patched [--blob blob.bin]
      a TEMP-only package (separate code path): file_id whitelist {254}, hard fail on 1/2/3 and any other
      entry; AOTA/ota.xml/board checks, inner AOTA, ACTH sums with data_size != 0, sdfs.bin identical;
      stock: everything byte-identical; patched: app.bin differs only in the ACTH size/checksum fields,
      system.test.require and the appended region.

Exit code 0 only if every check passes. Needs python3 + capstone (blob disassembly).
"""
import argparse
import hashlib
import lzma
import re
import struct
import sys
import xml.etree.ElementTree as ET
import zlib

from capstone import Cs, CS_ARCH_ARM, CS_MODE_THUMB, CS_MODE_MCLASS, CS_MODE_V8
from capstone.arm import ARM_OP_IMM, ARM_OP_MEM, ARM_OP_REG, ARM_REG_PC

STOCK_MD5 = '4e2b1936745b0057e024ee264c0ddc66'
STOCK_APP_SHA1 = 'fe1582d317ffc8c7f7d768ab2d76fc0ddbb7c27d'
VA = 0x10000000
SYSTEST_REC = 0x26e1a4                 # JsModule::Data {name, require} of "system.test"
STOCK_APP_END = 0x2dee80               # appended code starts here
A = None                               # parsed arguments (set in main)
VERSION_STR = 0x27f4ca                 # "1.77.1.88216R": the watch's only version string (WearPro reads it)
VERSION_BYTE = VERSION_STR + 5         # the patch digit; the only allowed change inside the string
VERSIONS = {'1.77.0': b'1.77.0.88216R\0', '1.77.1': b'1.77.1.88216R\0'}
KSDFS = (0x2ded44, 0x2dee80)           # read at a fixed VA by the runtime (0x100a1958); must not move
HDR_FIELDS = (0x18, 0x24)              # img_size, img_chksum, hdr_chksum
MBREC_LIMIT_MIN = 0x2fe400             # mbrec image-size limit L is >= this (stock boots; see README)

# firmware entry points / data the blob may reference (src/gxws.c + native/crypto_bind.c)
ALLOWED_CODE = {
    0x102414ab: 'JsVM::newObject', 0x101c379d: 'JsValue::setProperty', 0x101c31e9: 'JsValue(JsFunction)',
    0x101c3181: 'JsValue(String&)', 0x101c3285: '~JsValue', 0x101c355d: 'JsValue::toString',
    0x101c3501: 'JsValue::toInt', 0x10241401: 'JsValue::isString', 0x1024140d: 'JsValue::isObject',
    0x101c396d: 'JsValue::arrayBuffer', 0x101c3989: 'JsValue::arrayBufferLength',
    0x101c3c89: 'JsVM::newArrayBuffer', 0x101e2ffd: 'String(const char*)', 0x1021eda7: 'String::initialization',
    0x101e301d: '~String', 0x1024a87f: 'operator new', 0x1024a851: 'operator delete',
    0x101ede9d: 'memcpy', 0x10165091: 'SignalBase::connect', 0x102141c9: 'SignalBase::disconnect',
    0x101a7731: 'MasWebsocketClient::ctor', 0x10213a93: '~PrimitiveObject',
    0x1009bf81: 'se_trng_init', 0x1009bfa9: 'se_trng_deinit',
}
ALLOWED_DATA = {0x102688c8: 'PrimitiveObject vtable'}
# peripheral registers the blob may address: only the TRNG block that hal_trng_get (0x1009bff4) drives
# (crypto_bind.c samples it itself, with a bounded ready wait)
ALLOWED_MMIO = {0x40020400: 'TRNG ctrl', 0x40020404: 'TRNG data lo', 0x40020408: 'TRNG data hi'}
JS_NAMES = [b'open', b'send', b'close', b'poll', b'pending', b'free', b'version', b'gxws-0.1',
            b'x25519', b'aesgcmSeal', b'aesgcmOpen', b'random', b'cryptoVersion', b'gxcrypto-0.1']

results = []

# Optional pinned in-place patches inside the stock range (2026-12-17). Kept separately from the builder's table:
# per site the VA, the stock instruction (capstone text), the patched instruction, and the instruction that must
# follow (it re-sets or does not read the flags, so a 16-bit movs cannot leak flags into a later branch).
FEATURE_SITES = {
    'alwayson': [
        (0x10087bea, 'ldrb r2, [r2]', 'movs r2, #0', 'cmp r2, #0'),
        (0x10024bb0, 'ldrb r3, [r3]', 'movs r3, #0', 'cmp r3, #0'),
        (0x100285ee, 'beq #0x100286ae', 'b #0x100286ae', None),
        (0x100283d6, 'bne #0x100283f0', 'b #0x100283f0', None),
        (0x100e6226, 'ldrb r3, [r5]', 'movs r3, #0', 'cbz r3, #0x100e6242'),
    ],
}
FEATURE_WORDS = {   # (VA of a literal word, stock value, patched value, VA of its only pc-relative user, user text, next)
    'heap900k': [(0x1015adb0, 768000, 921600, 0x1015ac1c, 'ldr r1, [pc, #0x190]', 'bl #0x101c3d3c')],
}
FEATURE_NAMES = sorted(set(FEATURE_SITES) | set(FEATURE_WORDS))


def _ins(app, va, n=1):
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS | CS_MODE_V8)
    out = []
    for i in md.disasm(app[va - VA:va - VA + 4 * n + 4], va):
        out.append(i)
        if len(out) == n:
            break
    return out


def _txt(i):
    return (i.mnemonic + ' ' + i.op_str).strip()


def check_features(app, sapp, names):
    """Checks every expected feature site; returns the set of file offsets these features may change."""
    allowed = set()
    for n in names:
        for va, s_txt, p_txt, nxt in FEATURE_SITES.get(n, []):
            o = va - VA
            si, pi = _ins(sapp, va, 2), _ins(app, va, 2)
            prev = [x for x in Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS | CS_MODE_V8).disasm(sapp[o - 8:o], va - 8)]
            ok = (len(si) == 2 and len(pi) == 2 and si[0].size == pi[0].size == 2 and _txt(si[0]) == s_txt
                  and _txt(pi[0]) == p_txt and app[o + 2:o + 6] == sapp[o + 2:o + 6]
                  and (nxt is None or _txt(pi[1]) == nxt) and not any(x.mnemonic.startswith('it') for x in prev))
            check('feature %s: %#x %r -> %r (halfword, not in an IT block%s)' % (n, va, s_txt, p_txt,
                  ', followed by %r' % nxt if nxt else ''), ok,
                  '%s -> %s' % (_txt(si[0]) if si else '?', _txt(pi[0]) if pi else '?'))
            allowed |= {o, o + 1}
        for va, sv, pv, user, utxt, nxt in FEATURE_WORDS.get(n, []):
            o = va - VA
            s_w, p_w = struct.unpack_from('<I', sapp, o)[0], struct.unpack_from('<I', app, o)[0]
            ui = _ins(app, user, 2)
            refs = []
            for off in range(max(0, o - 4100), o, 2):       # every pc-relative load of this word (16- and 32-bit)
                h = struct.unpack_from('<H', sapp, off)[0]
                a = VA + off
                if h >> 11 == 0b01001 and ((a + 4) & ~3) + (h & 0xff) * 4 == va:
                    refs.append(a)
                if h == 0xf8df and ((a + 4) & ~3) + (struct.unpack_from('<H', sapp, off + 2)[0] & 0xfff) == va:
                    refs.append(a)
            ok = (s_w == sv and p_w == pv and len(ui) == 2 and _txt(ui[0]) == utxt and _txt(ui[1]) == nxt
                  and refs == [user] and va % 4 == 0)
            check('feature %s: literal %#x %d -> %d, its only pc-relative user %#x %r then %r' % (n, va, sv, pv, user, utxt, nxt),
                  ok, 'stock %d patched %d users %s' % (s_w, p_w, [hex(x) for x in refs]))
            allowed |= set(range(o, o + 4))
    return allowed


def check(name, ok, info=''):
    results.append((name, bool(ok)))
    print(('PASS ' if ok else 'FAIL ') + name + (('  [' + info + ']') if info else ''))
    return ok


def crc(b):
    return zlib.crc32(b) & 0xffffffff


def words_sum(b):
    return sum(struct.unpack('<%dI' % (len(b) // 4), b)) & 0xffffffff


# ------------------------------------------------------------------ AOTA (re-implemented)
def parse_aota(d, tag):
    magic, hcrc, hver, hsize, fcnt, flag, diro, datao, dsize, dcrc = struct.unpack_from('<4sIHHHHHHII', d, 0)
    ok = check(f'{tag}: AOTA magic, header version 0x0100, header size 0x400, dir@0x200, data@0x400',
               magic == b'AOTA' and hver == 0x100 and hsize == 0x400 and diro == 0x200 and datao == 0x400)
    if not ok:
        raise SystemExit(1)
    check(f'{tag}: header crc32 = crc32(hdr[8:0x200] + dir[0x200:0x400])', crc(d[8:0x400]) == hcrc, '%#010x' % hcrc)
    check(f'{tag}: data_size == file length and data crc32 over [0x400:end]',
          dsize == len(d) and crc(d[0x400:dsize]) == dcrc, 'size %#x crc %#010x' % (dsize, dcrc))
    files, spans, okc = {}, [], True
    for i in range(fcnt):
        raw = d[0x200 + 0x20 * i:0x220 + 0x20 * i]
        name = raw[:12].rstrip(b'\0').decode()
        off, length = struct.unpack_from('<II', raw, 16)
        c = struct.unpack_from('<I', raw, 28)[0]
        body = d[off:off + length]
        okc &= off % 512 == 0 and off + length <= len(d) and len(body) == length and crc(body) == c
        okc &= raw[12:16] == b'\0' * 4 and raw[24:28] == b'\0' * 4
        okc &= d[off + length:(off + length + 511) & ~511] == b'\0' * (((off + length + 511) & ~511) - off - length)
        spans.append((off, off + length))
        files[name] = body
    spans.sort()
    okc &= all(a[1] <= b[0] for a, b in zip(spans, spans[1:])) and (not spans or spans[0][0] >= 0x400)
    okc &= d[0x200 + 0x20 * fcnt:0x400] == b'\0' * (0x200 - 0x20 * fcnt)
    check(f'{tag}: {fcnt} dir entries: crc32, 512-aligned, in bounds, no overlap, zero padding', okc,
          ', '.join(files))
    return dict(files=files, order=[n for n in files], ver=d[0x40:0x200], flag=flag)


# ------------------------------------------------------------------ 'LZMA' chunk chain (re-implemented)
def parse_chain(b, tag):
    o, raw, chunks = 0, b'', []
    while o < len(b):
        if b[o:o + 4] != b'LZMA':
            return None, chunks
        hs, cs, rs = struct.unpack_from('<III', b, o + 4)
        xz = b[o + hs:o + hs + cs]
        dec = lzma.LZMADecompressor(format=lzma.FORMAT_XZ)
        r = dec.decompress(xz)
        if not dec.eof or dec.unused_data or len(r) != rs or dec.check != lzma.CHECK_CRC64:
            return None, chunks
        chunks.append(dict(off=o, hs=hs, cs=cs, rs=rs, xz=xz, raw=r))
        raw += r
        o += hs + cs
    return (raw if o == len(b) else None), chunks


def xz_dict_byte(xz):
    # stream header (12 B), block header: size, flags, filter id 0x21 (LZMA2), props size 1, dict byte
    bh = xz[12:]
    nfilt = (bh[1] & 3) + 1
    p = 2 + (8 if bh[1] & 0x40 else 0) + (8 if bh[1] & 0x80 else 0)
    if nfilt != 1 or bh[p] != 0x21 or bh[p + 1] != 1:
        return None
    return bh[p + 2]


# ------------------------------------------------------------------ ota.xml
def parse_xml(b):
    root = ET.fromstring(b)
    fv = {e.tag: e.text for e in root.find('firmware_version')}
    parts = []
    for p in root.find('partitions').findall('partition'):
        g = {e.tag: e.text for e in p}
        parts.append(dict(type=g['type'], name=g['name'], file_id=int(g['file_id']), storage_id=int(g['storage_id']),
                          file_name=g['file_name'], file_size=int(g['file_size'], 16),
                          orig_size=int(g['orig_size'], 16), checksum=int(g['checksum'], 16)))
    num = int(root.find('partitions').find('partitionsNum').text)
    return fv, parts, num


def acpt(raw):
    n, es = struct.unpack_from('<HH', raw, 8)
    out = {}
    for i in range(n):
        e = raw[0x10 + es * i:0x10 + es * (i + 1)]
        nm = e[:8].rstrip(b'\0').decode()
        out[(nm, e[9])] = struct.unpack_from('<II', e, 12)
    return out


# ------------------------------------------------------------------ blob disassembly
def analyse_blob(app, entry):
    """Recursive-descent disassembly of the appended code, starting at system.test.require.
    Function pointers loaded as constants (MOVW/MOVT pairs or literal pools) become new roots, so the
    JS methods registered through JsValue(JsFunction) are covered too."""
    lo, hi = VA + STOCK_APP_END, VA + len(app)
    md = Cs(CS_ARCH_ARM, CS_MODE_THUMB | CS_MODE_MCLASS | CS_MODE_V8)
    md.detail = True
    st = dict(fns=set(), insns={}, ext=set(), consts=set(), indirect=0, traps=[])
    roots = [entry & ~1]
    while roots:
        disasm_fn(app, roots.pop(), st, md, lo, hi)
        roots = sorted({v & ~1 for v in st['consts'] if lo <= v < hi and v & 1} - st['fns'])
    bad = []
    mmio = sorted(v for v in st['consts'] if 0x40000000 <= v < 0x50000000)  # ATS3085S peripheral space
    for v in st['consts']:
        if VA <= v < VA + 0x400000 and not (lo <= v < hi):
            if v & 1 and v in ALLOWED_CODE:
                st['ext'].add(v)
            elif v not in ALLOWED_DATA:
                bad.append(hex(v))
    covered = sum(i.size for i in st['insns'].values())
    return dict(ext=st['ext'], bad=bad, fns=st['fns'], covered=covered, size=hi - lo, indirect=st['indirect'],
                traps=st['traps'], mmio=mmio)


def disasm_fn(app, f, st, md, lo, hi):
    if f in st['fns'] or not (lo <= f < hi):
        return
    st['fns'].add(f)
    rd32 = lambda a: struct.unpack_from('<I', app, a - VA)[0]
    work, calls = [f], []
    while work:
        pc = work.pop()
        if pc in st['insns'] or not (lo <= pc < hi):
            continue
        regs = {}
        for i in md.disasm(app[pc - VA:hi - VA], pc):
            if i.address in st['insns']:
                break
            st['insns'][i.address] = i
            mn = i.mnemonic.split('.')[0]
            ops = i.operands
            uncond = i.cc in (0, 15)  # ARM_CC_INVALID / ARM_CC_AL
            if mn in ('udf', 'bkpt', 'svc'):
                st['traps'].append(hex(i.address))
            handled = True
            if mn == 'movw' and ops[1].type == ARM_OP_IMM:
                regs[ops[0].reg] = ('lo', ops[1].imm & 0xffff)
            elif mn == 'movt' and ops[1].type == ARM_OP_IMM and regs.get(ops[0].reg, ('',))[0] == 'lo':
                v = regs[ops[0].reg][1] | ((ops[1].imm & 0xffff) << 16)
                regs[ops[0].reg] = ('full', v)
                st['consts'].add(v)
            elif mn in ('add', 'adds', 'sub', 'subs', 'addw', 'subw') and ops[-1].type == ARM_OP_IMM \
                    and len(ops) in (2, 3) and regs.get(ops[-2].reg, ('',))[0] == 'full':
                # clang derives nearby firmware addresses from one MOVW/MOVT base (e.g. TRNG init + 0x28)
                k = ops[-1].imm if mn.startswith('add') else -ops[-1].imm
                v = (regs[ops[-2].reg][1] + k) & 0xffffffff
                regs[ops[0].reg] = ('full', v)
                st['consts'].add(v)
            elif mn == 'mov' and len(ops) == 2 and ops[1].type == ARM_OP_REG and regs.get(ops[1].reg, ('',))[0] == 'full':
                regs[ops[0].reg] = regs[ops[1].reg]
            elif mn == 'ldr' and len(ops) == 2 and ops[1].type == ARM_OP_MEM and ops[1].mem.base == ARM_REG_PC:
                a = ((i.address + 4) & ~3) + ops[1].mem.disp
                if lo <= a < hi - 3:
                    st['consts'].add(rd32(a))
                    regs[ops[0].reg] = ('full', rd32(a))
            else:
                handled = False
            if not handled or mn == 'mov' and ops[0].reg not in regs:
                for r in i.regs_access()[1]:  # any other write kills what we knew about a register
                    regs.pop(r, None)
            if mn in ('bl', 'blx') and ops[0].type == ARM_OP_IMM:
                t = ops[0].imm
                if lo <= t < hi:
                    calls.append(t)
                else:
                    st['ext'].add(t | 1)
                continue
            if mn == 'blx' and ops[0].type == ARM_OP_REG:
                st['indirect'] += 1
                continue
            if mn == 'bx' and uncond:
                break  # return, or tail call through a register
            if mn in ('b', 'cbz', 'cbnz'):
                t = ops[-1].imm
                if lo <= t < hi:
                    work.append(t)
                else:
                    st['ext'].add(t | 1)  # tail call into the firmware
                if mn == 'b' and uncond:
                    break
                continue
            if mn == 'pop' and uncond and any(o.type == ARM_OP_REG and o.reg == ARM_REG_PC for o in ops):
                break
            if mn == 'ldr' and uncond and ops[0].type == ARM_OP_REG and ops[0].reg == ARM_REG_PC:
                break
    for c in calls:
        disasm_fn(app, c, st, md, lo, hi)


# ------------------------------------------------------------------ TEMP-only packages (separate code path)
BOARD = 'A5S27GLY'
TEMP_ONLY_FILE_IDS = {254}             # whitelist: fw0_temp only
FORBIDDEN_FILE_IDS = {1: 'BOOT', 2: 'SYS_PARAM', 3: 'RECOVERY'}
INNER_FILE_IDS = {4: ('SYSTEM', 'fw0_sys', 'app.bin'), 5: ('DATA', 'fw0_sdfs', 'sdfs.bin')}


def ver_board(ver):
    # version block at 0x40: version_name[32], board_name[24], ... (Actions build_ota_image.py fw_version)
    return ver[0x20:0x38].split(b'\0')[0].decode('latin-1')


def temp_only_xml_norm(x, keep_only_temp):
    """Normalise an outer ota.xml text for comparison: optionally drop every non-TEMP partition block
    and set partitionsNum to 1 (what a TEMP-only package must look like), then mask the TEMP
    file_size / orig_size / checksum values."""
    if keep_only_temp:
        for blk in re.findall(r'\t<partition>\r?\n.*?</partition>\r?\n', x, re.S):
            if '<file_name>TEMP.bin</file_name>' not in blk:
                x = x.replace(blk, '', 1)
        x = re.sub(r'<partitionsNum>\d+</partitionsNum>', '<partitionsNum>1</partitionsNum>', x)
    return re.sub(r'<(file_size|orig_size|checksum)>0x[0-9a-fA-F]+</', r'<\1>X</', x)


def validate_temp_only(a, S, P):
    """TEMP-only package: exactly one partition (fw0_temp, file_id 254). --expect stock: TEMP.bin and
    everything inside it byte-identical to stock. --expect patched: app.bin differs from stock only in
    the ACTH size/checksum fields, the system.test.require pointer and the appended blob region."""
    print('stock  ', a.stock, len(S), hashlib.sha256(S).hexdigest())
    print('package', a.patched, len(P), hashlib.sha256(P).hexdigest())
    PKG.append((a.patched, hashlib.sha256(P).hexdigest()))
    check('stock OTA is fw 1.77.1 C191 D2 (md5 %s)' % STOCK_MD5, hashlib.md5(S).hexdigest() == STOCK_MD5)
    check('package is not the stock file', S != P)

    # ---- outer AOTA
    so, po = parse_aota(S, 'stock outer'), parse_aota(P, 'outer')
    check('outer: version block (0x40..0x200) identical to stock', so['ver'] == po['ver'])
    check('outer: version block board_name == %s' % BOARD, ver_board(po['ver']) == BOARD, ver_board(po['ver']))
    check('outer: header flag identical to stock', so['flag'] == po['flag'])
    check('outer: AOTA files are exactly [ota.xml, TEMP.bin]', po['order'] == ['ota.xml', 'TEMP.bin'], str(po['order']))
    if 'ota.xml' not in po['files'] or 'TEMP.bin' not in po['files']:
        return finish()

    # ---- outer ota.xml
    sfv, sparts, _ = parse_xml(so['files']['ota.xml'])
    fv, parts, num = parse_xml(po['files']['ota.xml'])
    check('outer ota.xml: firmware_version block identical to stock', fv == sfv, str(fv))
    check('outer ota.xml: board_name == %s' % BOARD, fv.get('board_name') == BOARD, str(fv.get('board_name')))
    check('outer ota.xml: partitionsNum == number of <partition> entries == 1', num == len(parts) == 1, '%d/%d' % (num, len(parts)))
    fids = [p['file_id'] for p in parts]
    bad = [f'{f}({FORBIDDEN_FILE_IDS[f]})' for f in fids if f in FORBIDDEN_FILE_IDS]
    check('outer ota.xml: no BOOT/SYS_PARAM/RECOVERY partition (file_id 1/2/3 or those types)',
          not bad and not any(p['type'] in ('BOOT', 'SYS_PARAM', 'RECOVERY') for p in parts), 'found ' + ','.join(bad) if bad else '')
    check('outer ota.xml: every file_id is in the whitelist {254}', set(fids) <= TEMP_ONLY_FILE_IDS, 'file_ids %s' % fids)
    st = [p for p in sparts if p['file_id'] == 254]
    check('outer ota.xml: the partition is TEMP / fw0_temp / file_id 254 / storage_id 1 / TEMP.bin, as in stock',
          len(st) == 1 and len(parts) == 1 and all(parts[0][k] == st[0][k] for k in ('type', 'name', 'file_id', 'storage_id', 'file_name')))
    sx, px = so['files']['ota.xml'].decode(), po['files']['ota.xml'].decode()
    check('outer ota.xml: text == stock with every non-TEMP block removed (only TEMP sizes/checksum differ)',
          temp_only_xml_norm(sx, True) == temp_only_xml_norm(px, False))
    temp = po['files']['TEMP.bin']
    tp = [p for p in parts if p['file_name'] == 'TEMP.bin']
    check('outer ota.xml TEMP.bin: file_size == orig_size == length, checksum == crc32(TEMP.bin)',
          len(tp) == 1 and tp[0]['file_size'] == tp[0]['orig_size'] == len(temp) and tp[0]['checksum'] == crc(temp),
          '%#x %#010x' % (len(temp), crc(temp)))
    table = acpt(parse_chain(so['files']['param.bin'], 'param')[0])
    fw0_sys, fw0_temp = table[('fw0_sys', 4)], table[('fw0_temp', 254)]
    check('TEMP: fits fw0_temp (%#x)' % fw0_temp[1], len(temp) <= fw0_temp[1], '%d bytes free' % (fw0_temp[1] - len(temp)))
    stemp = so['files']['TEMP.bin']
    if a.expect == 'stock':
        check('rollback: TEMP.bin byte-identical to stock TEMP.bin', temp == stemp)
    else:
        check('patched: TEMP.bin differs from stock TEMP.bin', temp != stemp)

    # ---- TEMP chunk chain
    traw, chunks = parse_chain(temp, 'TEMP')
    straw, schunks = parse_chain(stemp, 'stock TEMP')
    if not check('TEMP: LZMA chunk chain fully decodes (XZ + CRC64, no trailing bytes)', traw is not None, '%d chunks' % len(chunks)):
        return finish()
    check('TEMP: chunk headers 16 bytes, raw 0x40000 per chunk except the last, compressed <= 0x40000',
          all(c['hs'] == 16 and c['cs'] <= 0x40000 and (c['rs'] == 0x40000 or (i == len(chunks) - 1 and 0 < c['rs'] <= 0x40000))
              for i, c in enumerate(chunks)))
    check('TEMP: XZ filter LZMA2 with the stock dictionary-size byte',
          {xz_dict_byte(c['xz']) for c in chunks} == {xz_dict_byte(c['xz']) for c in schunks})

    # ---- inner AOTA
    si, pi = parse_aota(straw, 'stock inner'), parse_aota(traw, 'inner')
    check('inner: version block and flag identical to stock', si['ver'] == pi['ver'] and si['flag'] == pi['flag'])
    check('inner: version block board_name == %s' % BOARD, ver_board(pi['ver']) == BOARD)
    if not check('inner: files are exactly [ota.xml, app.bin, sdfs.bin]', pi['order'] == ['ota.xml', 'app.bin', 'sdfs.bin'], str(pi['order'])):
        return finish()
    ifv, iparts, inum = parse_xml(pi['files']['ota.xml'])
    sifv, _, _ = parse_xml(si['files']['ota.xml'])
    check('inner ota.xml: firmware_version identical to stock, board_name == %s' % BOARD,
          ifv == sifv and ifv.get('board_name') == BOARD, str(ifv.get('board_name')))
    check('inner ota.xml: partitionsNum == 2, file_ids exactly {4: fw0_sys app.bin, 5: fw0_sdfs sdfs.bin}',
          inum == len(iparts) == 2 and sorted(p['file_id'] for p in iparts) == [4, 5]
          and all(INNER_FILE_IDS[p['file_id']] == (p['type'], p['name'], p['file_name']) and p['storage_id'] == 1 for p in iparts),
          ','.join('%d:%s' % (p['file_id'], p['file_name']) for p in iparts))
    for p in iparts:
        body = pi['files'].get(p['file_name'], b'')
        check(f'inner ota.xml {p["file_name"]}: file_size == orig_size == length, checksum == crc32',
              p['file_size'] == p['orig_size'] == len(body) and crc(body) == p['checksum'], '%#x %#010x' % (len(body), p['checksum']))
    sxml, pxml = si['files']['ota.xml'].decode(), pi['files']['ota.xml'].decode()
    norm = lambda x: re.sub(r'(<file_name>app\.bin</file_name>\r?\n\t\t<file_size>)0x[0-9a-f]+(</file_size>\r?\n\t\t<orig_size>)0x[0-9a-f]+(</orig_size>\r?\n\t\t<checksum>)0x[0-9a-f]+', r'\1X\2X\3X', x)
    if a.expect == 'stock':
        check('inner ota.xml byte-identical to stock', sxml == pxml)
    else:
        check('inner ota.xml: differs from stock only in app.bin file_size/orig_size/checksum', norm(sxml) == norm(pxml))
    check('inner sdfs.bin byte-identical to stock', pi['files']['sdfs.bin'] == si['files']['sdfs.bin'])

    # ---- inner app.bin (ACTHHTCA)
    app, sapp = pi['files']['app.bin'], si['files']['app.bin']
    check('stock app.bin sha1 %s' % STOCK_APP_SHA1[:12], hashlib.sha1(sapp).hexdigest() == STOCK_APP_SHA1)
    hs = struct.unpack_from('<H', app, 0x24)[0]
    img_size, ick, hck = struct.unpack_from('<III', app, 0x18)
    check('app: ACTHHTCA magic, header size 0x200, other header bytes identical to stock',
          app[:8] == b'ACTHHTCA' and hs == 0x200 and app[:0x18] == sapp[:0x18] and app[0x24:0x200] == sapp[0x24:0x200])
    check('app: ACTH data_size (img_size @0x18) != 0 (mbrec skips the data check when it is 0)', img_size != 0, '%#x' % img_size)
    data = app[hs:hs + img_size]
    check('app: img_chksum == ~sum32(image data)',
          img_size % 4 == 0 and len(data) == img_size and ick == (~words_sum(data)) & 0xffffffff, 'img_size %#x img_chksum %#010x' % (img_size, ick))
    h0 = bytearray(app[:hs]); h0[0x20:0x24] = b'\0' * 4
    check('app: hdr_chksum == ~sum32(header with +0x20 zeroed), sum32(header) == 0xffffffff',
          hck == (~words_sum(bytes(h0))) & 0xffffffff and words_sum(app[:hs]) == 0xffffffff, '%#010x' % hck)
    check('app: header + img_size <= file length, fits fw0_sys (%#x) and the mbrec size limit' % fw0_sys[1],
          hs + img_size <= len(app) <= fw0_sys[1] and hs + img_size <= MBREC_LIMIT_MIN, '%#x' % len(app))
    if a.expect == 'stock':
        # (stock app.bin ends with the ksdfs record after the ACTH image, so no padding rule applies)
        check('rollback: app.bin byte-identical to stock', app == sapp)
        return finish()
    check('patched app: bytes after the image are zero padding, length 512-aligned',
          app[hs + img_size:] == b'\0' * (len(app) - hs - img_size) and len(app) % 512 == 0)
    want_ver = VERSIONS[getattr(A, 'expect_version', '1.77.0')]
    check('patched app: version string == %r (product number 88216 unchanged)' % want_ver[:-1].decode(),
          app[VERSION_STR:VERSION_STR + len(want_ver)] == want_ver, repr(app[VERSION_STR:VERSION_STR + 14]))
    allowed = set(range(*HDR_FIELDS)) | set(range(SYSTEST_REC + 4, SYSTEST_REC + 8)) | {VERSION_BYTE}
    if A.expect_feature:
        allowed |= check_features(app, sapp, A.expect_feature)
    diffs = [i for i in range(min(len(app), len(sapp))) if app[i] != sapp[i]]
    check('patched app: in the stock range only img_size/img_chksum/hdr_chksum (0x18..0x24) and '
          'system.test.require (0x26e1a8) differ; the rest of the change is the appended region >= 0x2dee80',
          len(app) > len(sapp) and diffs and all(i in allowed for i in diffs),
          '%d bytes differ: %s' % (len(diffs), ','.join(hex(x) for x in diffs[:16])))
    check('patched app: ksdfs record 0x2ded44..0x2dee80 untouched', app[KSDFS[0]:KSDFS[1]] == sapp[KSDFS[0]:KSDFS[1]])
    name_ptr, req = struct.unpack_from('<II', app, SYSTEST_REC)
    blob_end = VA + hs + img_size
    check('patched app: system.test record name -> "system.test", require -> Thumb entry inside the appended blob',
          name_ptr == 0x102ccc68 and app[name_ptr - VA:name_ptr - VA + 12] == b'system.test\0'
          and req & 1 and VA + STOCK_APP_END <= (req & ~1) < blob_end, '%#x' % req)
    if a.blob:
        b = open(a.blob, 'rb').read()
        check('patched app: appended region == --blob file, then only zero padding',
              app[STOCK_APP_END:STOCK_APP_END + len(b)] == b and not any(app[STOCK_APP_END + len(b):]), '%d bytes' % len(b))
    r = analyse_blob(app[:hs + img_size], req)
    unknown = [hex(x) for x in sorted(r['ext']) if x not in ALLOWED_CODE]
    check('patched blob: every call / constant leaving the blob is allow-listed; only TRNG MMIO; no udf/bkpt/svc',
          not unknown and not r['bad'] and set(r['mmio']) <= set(ALLOWED_MMIO) and not r['traps'] and len(r['fns']) >= 10,
          '%d functions, unknown %s %s' % (len(r['fns']), unknown, r['bad']))
    return finish()


PKG = []


def finish():
    for path, h in PKG:
        print('PACKAGE sha256 %s  %s' % (h, path))
    n_ok = sum(1 for _, ok in results if ok)
    print(f'VALIDATION: {n_ok}/{len(results)} checks passed' + (' - ALL PASS' if n_ok == len(results) else ' - FAILED'))
    sys.exit(0 if n_ok == len(results) else 1)


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--stock', required=True)
    ap.add_argument('--patched', required=True)
    ap.add_argument('--dump-app')
    ap.add_argument('--rollback', action='store_true', help='validate a stock-content rollback package')
    ap.add_argument('--temp-only', action='store_true', help='validate a TEMP-only package (file_id 254 only)')
    ap.add_argument('--expect', choices=('stock', 'patched'), help='with --temp-only: stock rollback or patched content')
    ap.add_argument('--expect-version', choices=sorted(VERSIONS), default='1.77.0',
                    help='patched builds: expected version label (default 1.77.0 = lowered so WearPro offers stock)')
    ap.add_argument('--blob', help='with --temp-only --expect patched: the linked blob the appended region must equal')
    ap.add_argument('--expect-feature', action='append', choices=FEATURE_NAMES,
                    help='patched builds: also allow (and require) this pinned in-place patch; repeatable')
    a = ap.parse_args()
    if a.expect_feature and (a.rollback or a.expect == 'stock'):
        ap.error('--expect-feature only applies to patched builds')
    global A
    A = a
    S = open(a.stock, 'rb').read()
    P = open(a.patched, 'rb').read()
    if a.temp_only:
        if not a.expect or a.rollback or a.dump_app:
            ap.error('--temp-only needs --expect stock|patched and excludes --rollback/--dump-app')
        validate_temp_only(a, S, P)
    print('stock  ', a.stock, len(S), hashlib.sha256(S).hexdigest())
    print('patched', a.patched, len(P), hashlib.sha256(P).hexdigest())
    check('stock OTA is fw 1.77.1 C191 D2 (md5 %s)' % STOCK_MD5, hashlib.md5(S).hexdigest() == STOCK_MD5)
    check('patched file is not the stock file', S != P)

    # ---- outer
    so, po = parse_aota(S, 'stock outer'), parse_aota(P, 'outer')
    check('outer: version block (0x40..0x200) identical to stock', so['ver'] == po['ver'])
    check('outer: header flag identical to stock', so['flag'] == po['flag'])
    sfv, sparts, _ = parse_xml(so['files']['ota.xml'])
    fv, parts, num = parse_xml(po['files']['ota.xml'])
    check('outer ota.xml: firmware_version block identical to stock', fv == sfv, str(fv))
    check('outer ota.xml: partitionsNum equals the number of <partition> entries', num == len(parts), str(num))
    names = [p['file_name'] for p in parts]
    check('outer: AOTA files == ota.xml + every partition file, same order as stock',
          po['order'] == ['ota.xml'] + names and [n for n in so['order'] if n in po['order']] == po['order'], str(po['order']))
    sp = {p['file_name']: p for p in sparts}
    check('outer ota.xml: every partition exists in stock with identical type/name/file_id/storage_id',
          all(p['file_name'] in sp and all(p[k] == sp[p['file_name']][k] for k in ('type', 'name', 'file_id', 'storage_id'))
              for p in parts))
    check('outer: BOOT (mbrec) and SYS_PARAM (param) are absent, or byte-identical to stock',
          all(p['type'] not in ('BOOT', 'SYS_PARAM') or po['files'][p['file_name']] == so['files'][p['file_name']]
              for p in parts), 'present: ' + ','.join(p['file_name'] for p in parts if p['type'] in ('BOOT', 'SYS_PARAM')) or 'none')
    sraw_param, _ = parse_chain(so['files']['param.bin'], 'param')
    table = acpt(sraw_param)
    fw0_sys = table[('fw0_sys', 4)]
    fw0_temp = table[('fw0_temp', 254)]
    print('       partition table (stock param.bin): fw0_sys off %#x size %#x, fw0_temp off %#x size %#x'
          % (fw0_sys + fw0_temp))
    for p in parts:
        body = po['files'][p['file_name']]
        if p['type'] == 'TEMP':
            check(f'outer ota.xml {p["file_name"]}: file_size == orig_size == length, checksum == crc32(file)',
                  p['file_size'] == p['orig_size'] == len(body) and crc(body) == p['checksum'], '%#x %#010x' % (len(body), p['checksum']))
        else:
            raw, _ = parse_chain(body, p['file_name'])
            check(f'outer ota.xml {p["file_name"]}: LZMA chain decodes, orig_size and checksum match the decompressed data',
                  raw is not None and p['file_size'] == len(body) and p['orig_size'] == len(raw) and crc(raw) == p['checksum'])
            check(f'outer {p["file_name"]}: byte-identical to stock (unchanged partition)', body == so['files'][p['file_name']])

    if a.rollback:
        want = [p['file_name'] for p in sparts if p['type'] not in ('BOOT', 'SYS_PARAM')]
        check('rollback: partitions == stock minus BOOT/SYS_PARAM, in stock order', names == want, ','.join(names))
        check('rollback: TEMP.bin byte-identical to stock (stock app.bin + sdfs.bin, stock LZMA chunks)',
              po['files'].get('TEMP.bin') == so['files']['TEMP.bin'])
        traw, _ = parse_chain(po['files']['TEMP.bin'], 'TEMP')
        si = parse_aota(traw, 'rollback inner') if traw else None
        check('rollback: inner app.bin is the stock build (sha1 %s)' % STOCK_APP_SHA1[:12],
              si is not None and hashlib.sha1(si['files']['app.bin']).hexdigest() == STOCK_APP_SHA1)
        n_ok = sum(1 for _, k in results if k)
        print(f'VALIDATION: {n_ok}/{len(results)} checks passed' + (' - ALL PASS' if n_ok == len(results) else ' - FAILED'))
        sys.exit(0 if n_ok == len(results) else 1)

    # ---- TEMP
    temp = po['files']['TEMP.bin']
    traw, chunks = parse_chain(temp, 'TEMP')
    straw, schunks = parse_chain(so['files']['TEMP.bin'], 'stock TEMP')
    check('TEMP: LZMA chunk chain fully decodes (16-byte headers, XZ + CRC64 verified, no trailing bytes)', traw is not None,
          '%d chunks' % len(chunks))
    check('TEMP: every chunk raw size 0x40000 except the last (<= 0x40000), header size 16',
          all(c['hs'] == 16 and (c['rs'] == 0x40000 or (i == len(chunks) - 1 and 0 < c['rs'] <= 0x40000)) for i, c in enumerate(chunks)))
    maxcs = max(c['cs'] for c in chunks)
    check('TEMP: largest compressed chunk <= 0x40000 (stock max %#x)' % max(c['cs'] for c in schunks), maxcs <= 0x40000, '%#x' % maxcs)
    sdict = {xz_dict_byte(c['xz']) for c in schunks}
    pdict = {xz_dict_byte(c['xz']) for c in chunks}
    check('TEMP: XZ filter is LZMA2 with the same dictionary-size byte as stock', pdict == sdict and None not in pdict, str(pdict))
    check('TEMP: compressed size fits fw0_temp (%#x)' % fw0_temp[1], len(temp) <= fw0_temp[1], '%#x, %d bytes free' % (len(temp), fw0_temp[1] - len(temp)))
    same = sum(1 for c, s in zip(chunks, schunks) if c['xz'] == s['xz'])
    print(f'       info: {same}/{len(chunks)} TEMP chunks byte-identical to stock')

    # ---- inner
    si, pi = parse_aota(straw, 'stock inner'), parse_aota(traw, 'inner')
    check('inner: version block and flag identical to stock', si['ver'] == pi['ver'] and si['flag'] == pi['flag'])
    check('inner: files are ota.xml, app.bin, sdfs.bin (as stock)', pi['order'] == si['order'] == ['ota.xml', 'app.bin', 'sdfs.bin'])
    ifv, iparts, inum = parse_xml(pi['files']['ota.xml'])
    sifv, siparts, _ = parse_xml(si['files']['ota.xml'])
    check('inner ota.xml: version block identical, partitionsNum == 2', ifv == sifv and inum == len(iparts) == 2)
    for p in iparts:
        body = pi['files'][p['file_name']]
        check(f'inner ota.xml {p["file_name"]}: file_size == orig_size == length, checksum == crc32',
              p['file_size'] == p['orig_size'] == len(body) and crc(body) == p['checksum'], '%#x %#010x' % (len(body), p['checksum']))
    sxml, pxml = si['files']['ota.xml'].decode(), pi['files']['ota.xml'].decode()
    norm = lambda x: re.sub(r'(<file_name>app\.bin</file_name>\r?\n\t\t<file_size>)0x[0-9a-f]+(</file_size>\r?\n\t\t<orig_size>)0x[0-9a-f]+(</orig_size>\r?\n\t\t<checksum>)0x[0-9a-f]+', r'\1X\2X\3X', x)
    check('inner ota.xml: differs from stock only in app.bin file_size/orig_size/checksum', norm(sxml) == norm(pxml) and sxml != pxml)
    check('inner sdfs.bin byte-identical to stock', pi['files']['sdfs.bin'] == si['files']['sdfs.bin'])

    # ---- app.bin
    app, sapp = pi['files']['app.bin'], si['files']['app.bin']
    check('stock app.bin sha1 %s' % STOCK_APP_SHA1[:12], hashlib.sha1(sapp).hexdigest() == STOCK_APP_SHA1)
    if a.dump_app:
        open(a.dump_app, 'wb').write(app)
    hs = struct.unpack_from('<H', app, 0x24)[0]
    img_size, ick, hck = struct.unpack_from('<III', app, 0x18)
    check('app: ACTHHTCA magic, header size 0x200, other header bytes identical to stock',
          app[:8] == b'ACTHHTCA' and hs == 0x200 and app[:0x18] == sapp[:0x18] and app[0x24:0x200] == sapp[0x24:0x200])
    data = app[hs:hs + img_size]
    check('app: img_chksum == ~sum32(img) and mbrec model sum32(img) + img_chksum + 1 == 0',
          len(data) == img_size and img_size % 4 == 0 and ick == (~words_sum(data)) & 0xffffffff
          and (words_sum(data) + ick + 1) & 0xffffffff == 0, 'img_size %#x img_chksum %#010x' % (img_size, ick))
    h0 = bytearray(app[:hs]); h0[0x20:0x24] = b'\0' * 4
    check('app: hdr_chksum == ~sum32(header with +0x20 zeroed) and sum32(full header) == 0xffffffff',
          hck == (~words_sum(bytes(h0))) & 0xffffffff and words_sum(app[:hs]) == 0xffffffff, '%#010x' % hck)
    check('app: header + img_size <= file length, bytes after the image are zero padding, length 512-aligned',
          hs + img_size <= len(app) and app[hs + img_size:] == b'\0' * (len(app) - hs - img_size) and len(app) % 512 == 0)
    check('app: fits fw0_sys (%#x) => also under the mbrec size limit (>= %#x)' % (fw0_sys[1], MBREC_LIMIT_MIN),
          len(app) <= fw0_sys[1] and hs + img_size <= MBREC_LIMIT_MIN, '%#x, %d bytes free' % (len(app), fw0_sys[1] - len(app)))
    want_ver = VERSIONS[getattr(A, 'expect_version', '1.77.0')]
    check('patched app: version string == %r (product number 88216 unchanged)' % want_ver[:-1].decode(),
          app[VERSION_STR:VERSION_STR + len(want_ver)] == want_ver, repr(app[VERSION_STR:VERSION_STR + 14]))
    allowed = set(range(*HDR_FIELDS)) | set(range(SYSTEST_REC + 4, SYSTEST_REC + 8)) | {VERSION_BYTE}
    if A.expect_feature:
        allowed |= check_features(app, sapp, A.expect_feature)
    diffs = [i for i in range(len(sapp)) if app[i] != sapp[i]]
    check('app: vs stock only img_size/img_chksum/hdr_chksum and system.test.require changed in the stock range',
          len(app) >= len(sapp) and all(i in allowed for i in diffs), '%d bytes differ: %s' % (len(diffs), ','.join(hex(x) for x in diffs)))
    check('app: ksdfs record 0x2ded44..0x2dee80 untouched', app[KSDFS[0]:KSDFS[1]] == sapp[KSDFS[0]:KSDFS[1]])
    name_ptr, req = struct.unpack_from('<II', app, SYSTEST_REC)
    check('app: system.test record name still -> "system.test"', name_ptr == 0x102ccc68 and app[name_ptr - VA:name_ptr - VA + 12] == b'system.test\0')
    blob_end = VA + hs + img_size
    check('app: system.test.require -> Thumb entry inside the appended blob',
          req & 1 and VA + STOCK_APP_END <= (req & ~1) < blob_end, '%#x' % req)
    check('app: blob ends below the fw0_sdfs XIP window (%#x)' % (VA + fw0_sys[1]), blob_end <= VA + fw0_sys[1], '%#x' % blob_end)

    # ---- blob
    blob = app[STOCK_APP_END:hs + img_size]
    r = analyse_blob(app[:hs + img_size], req)
    ext = sorted(r['ext'])
    check('blob: recursive disassembly from system.test.require reaches %d functions without invalid instructions' % len(r['fns']),
          len(r['fns']) >= 10, '%d of %d bytes are reachable code, %d indirect calls (vtable / fn-pointer)' % (r['covered'], r['size'], r['indirect']))
    unknown = [hex(x) for x in ext if x not in ALLOWED_CODE]
    check('blob: every call / address constant leaving the blob is an allow-listed firmware entry point or vtable',
          not unknown and not r['bad'], 'unknown: %s %s' % (unknown, r['bad']) if unknown or r['bad'] else '')
    print('       firmware entry points referenced: ' + ', '.join(f'{ALLOWED_CODE[x]}@{x:#x}' for x in ext))
    check('blob: references all %d allow-listed firmware entry points (gxws + crypto + TRNG init/deinit)' % len(ALLOWED_CODE),
          set(ext) == set(ALLOWED_CODE), '%d/%d' % (len(ext), len(ALLOWED_CODE)))
    check('blob: the only peripheral addresses it builds are the TRNG registers (ctrl referenced)',
          set(r['mmio']) <= set(ALLOWED_MMIO) and 0x40020400 in r['mmio'], ', '.join(hex(x) for x in r['mmio']))
    check('blob: no reachable udf/bkpt/svc instructions', not r['traps'], str(r['traps']))
    missing = [n.decode() for n in JS_NAMES if n + b'\0' not in blob]
    check('blob: contains the JS property names and version strings of gxws + crypto', not missing, 'missing %s' % missing)

    n_ok = sum(1 for _, ok in results if ok)
    print(f'VALIDATION: {n_ok}/{len(results)} checks passed' + (' - ALL PASS' if n_ok == len(results) else ' - FAILED'))
    sys.exit(0 if n_ok == len(results) else 1)


if __name__ == '__main__':
    main()
