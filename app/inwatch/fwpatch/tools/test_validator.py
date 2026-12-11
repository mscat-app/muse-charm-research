#!/usr/bin/env python3
"""Negative tests for validate_ota.py: build deliberately broken variants of the patched OTA (most of
them with every container CRC recomputed, so only the semantic checks can catch them) and require the
validator to reject each one with the expected check. Also requires the --keep-boot-param variant to
pass. Writes the variants (vendor-derived) under WORK/negtest/ and deletes each after use.

usage: test_validator.py --stock STOCK.bin --patched PATCHED.bin --work WORK [--python PY]
       test_validator.py --stock STOCK.bin --work WORK --temp-only-rollback R.bin --temp-only-patched P.bin
                         [--patched PATCHED_4PART.bin] [--blob blob.bin] [--python PY]
           TEMP-only mode: packages with file_id 1/2/3, an extra resource entry, an unlisted AOTA file, a
           relabelled TEMP, bad CRCs, ACTH data_size == 0, wrong board names, a changed sdfs.bin or stock
           code byte, and the wrong --expect must all be rejected; both TEMP-only packages must pass.
"""
import argparse
import os
import struct
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import otalib as L  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
VA = 0x10000000


def unpack(ota):
    outer = L.aota_unpack(ota)
    of = dict(outer['entries'])
    traw, _ = L.lzma_decode(of['TEMP.bin'])
    inner = L.aota_unpack(traw)
    return outer, inner


def repack(outer, inner, app, fix_inner_xml=True):
    ient = []
    for n, b in inner['entries']:
        if n == 'app.bin':
            b = app
        ient.append((n, b))
    if fix_inner_xml:
        x = dict(ient)['ota.xml'].decode()
        x = L.xml_set_file(x, 'app.bin', len(app), len(app), L.crc32(app))
        ient = [(n, x.encode() if n == 'ota.xml' else b) for n, b in ient]
    temp = L.lzma_encode(L.aota_pack(ient, inner['flag'], inner['ver_block']))
    oent = []
    ox = dict(outer['entries'])['ota.xml'].decode()
    ox = L.xml_set_file(ox, 'TEMP.bin', len(temp), len(temp), L.crc32(temp))
    for n, b in outer['entries']:
        oent.append((n, ox.encode() if n == 'ota.xml' else temp if n == 'TEMP.bin' else b))
    return L.aota_pack(oent, outer['flag'], outer['ver_block'])


def _imm16(h1, h2):
    return ((h1 & 0xf) << 12) | (((h1 >> 10) & 1) << 11) | (((h2 >> 12) & 7) << 8) | (h2 & 0xff)


def _set16(h1, h2, v):
    h1 = (h1 & 0xfbf0) | ((v >> 12) & 0xf) | (((v >> 11) & 1) << 10)
    h2 = (h2 & 0x8f00) | (((v >> 8) & 7) << 12) | (v & 0xff)
    return h1, h2


def retarget_movw_movt(x, lo, hi, old, new):
    """Find a MOVW/MOVT pair in the blob that builds `old` and make it build `new` (the blob calls
    firmware functions through such constants + blx)."""
    for o in range(lo - VA, hi - VA - 8, 2):
        a1, a2, b1, b2 = struct.unpack_from('<HHHH', x, o)
        if (a1 & 0xfbf0) == 0xf240 and (b1 & 0xfbf0) == 0xf2c0 and (a2 >> 8) & 0xf == (b2 >> 8) & 0xf:
            if _imm16(a1, a2) == old & 0xffff and _imm16(b1, b2) == old >> 16:
                a1, a2 = _set16(a1, a2, new & 0xffff)
                b1, b2 = _set16(b1, b2, new >> 16)
                struct.pack_into('<HHHH', x, o, a1, a2, b1, b2)
                return o
    raise SystemExit('no MOVW/MOVT pair for %#x found' % old)


def retarget_const(x, lo, hi, old, new):
    """Make the blob build `new` where it builds `old`: a MOVW/MOVT pair (adjacent, or the MOVT up to
    8 halfwords after the MOVW on the same register), else a literal-pool word."""
    try:
        return retarget_movw_movt(x, lo, hi, old, new)
    except SystemExit:
        pass
    for o in range(lo - VA, hi - VA - 4, 2):
        a1, a2 = struct.unpack_from('<HH', x, o)
        if (a1 & 0xfbf0) != 0xf240 or _imm16(a1, a2) != old & 0xffff:
            continue
        reg = (a2 >> 8) & 0xf
        for q in range(o + 4, min(o + 20, hi - VA - 4), 2):
            b1, b2 = struct.unpack_from('<HH', x, q)
            if (b1 & 0xfbf0) == 0xf2c0 and (b2 >> 8) & 0xf == reg and _imm16(b1, b2) == old >> 16:
                struct.pack_into('<HH', x, o, *_set16(a1, a2, new & 0xffff))
                struct.pack_into('<HH', x, q, *_set16(b1, b2, new >> 16))
                return o
    for o in range((lo - VA + 3) & ~3, hi - VA - 3, 4):
        if struct.unpack_from('<I', x, o)[0] == old:
            struct.pack_into('<I', x, o, new)
            return o
    raise SystemExit('constant %#x not found in the blob' % old)


# ------------------------------------------------------------------ TEMP-only packages
def _xml_block(file_name, typ, name, fid, data, orig=None):
    """A vendor-formatted (CRLF, tabs) <partition> block, as in the stock outer ota.xml."""
    raw = orig if orig is not None else data
    return ('\t<partition>\r\n\t\t<type>%s</type>\r\n\t\t<name>%s</name>\r\n\t\t<file_id>%d</file_id>\r\n'
            '\t\t<storage_id>1</storage_id>\r\n\t\t<file_name>%s</file_name>\r\n\t\t<file_size>%#x</file_size>\r\n'
            '\t\t<orig_size>%#x</orig_size>\r\n\t\t<checksum>%#x</checksum>\r\n\t</partition>\r\n'
            % (typ, name, fid, file_name, len(data), len(raw), L.crc32(raw)))


def _add_partition(xml, blk):
    xml = xml.replace('\t</partitions>', blk + '\t</partitions>')
    n = xml.count('\t<partition>\r\n')
    return xml.replace(xml[xml.index('<partitionsNum>'):xml.index('</partitionsNum>')], '<partitionsNum>%d' % n)


def temp_only_tests(a, d):
    """Negative tests for validate_ota.py --temp-only. Every variant except the two deliberate CRC
    breaks has all AOTA / ota.xml / ACTH checksums recomputed, so only the semantic rules can catch it."""
    R, P = open(a.temp_only_rollback, 'rb').read(), open(a.temp_only_patched, 'rb').read()
    stock = L.aota_unpack(open(a.stock, 'rb').read())
    sx = dict(stock['entries'])
    sxml = sx['ota.xml'].decode()
    outer = L.aota_unpack(P)
    ox = dict(outer['entries'])
    oxml, temp = ox['ota.xml'].decode(), ox['TEMP.bin']
    traw, _ = L.lzma_decode(temp)
    inner = L.aota_unpack(traw)
    ix = dict(inner['entries'])

    def pack(entries, xml=None, ver=None):
        """outer package: ota.xml first (fixed up for TEMP.bin), then the given (name, data) entries"""
        xml = oxml if xml is None else xml
        t = dict(entries).get('TEMP.bin')
        if t is not None:
            xml = L.xml_set_file(xml, 'TEMP.bin', len(t), len(t), L.crc32(t))
        return L.aota_pack([('ota.xml', xml.encode())] + entries, outer['flag'], outer['ver_block'] if ver is None else ver)

    def with_inner(app=None, sdfs=None, ixml=None):
        app = ix['app.bin'] if app is None else app
        sdfs = ix['sdfs.bin'] if sdfs is None else sdfs
        x = ix['ota.xml'].decode() if ixml is None else ixml
        x = L.xml_set_file(x, 'app.bin', len(app), len(app), L.crc32(app))
        x = L.xml_set_file(x, 'sdfs.bin', len(sdfs), len(sdfs), L.crc32(sdfs))
        t = L.lzma_encode(L.aota_pack([('ota.xml', x.encode()), ('app.bin', app), ('sdfs.bin', sdfs)],
                                      inner['flag'], inner['ver_block']))
        return pack([('TEMP.bin', t)])

    def stock_block(fn):
        m = L.xml_block_for(sxml, fn)
        return m.group(0)

    def add_stock_part(fn):
        return pack([('TEMP.bin', temp), (fn, sx[fn])], _add_partition(oxml, stock_block(fn)))

    def flip(b, off):
        b = bytearray(b)
        b[off] ^= 1
        return bytes(b)

    def app_zero_size():
        x = bytearray(ix['app.bin'])
        struct.pack_into('<I', x, 0x18, 0)
        L.acth_fix(x)
        return with_inner(app=bytes(x))

    def app_stock_byte():
        x = bytearray(ix['app.bin'])
        x[0x1000] ^= 1
        L.acth_fix(x)
        return with_inner(app=bytes(x))

    def app_version(ch):
        def f():
            x = bytearray(ix['app.bin'])
            x[0x27f4cf] = ord(ch)
            L.acth_fix(x)
            return with_inner(app=bytes(x))
        return f

    fake_rec = bytes(0x200)  # synthetic zero-filled stand-in for a recovery image
    ver_bad = bytearray(outer['ver_block'])
    ver_bad[0x27] ^= 0x01  # last character of the board name 'A5S27GLY' in the version block
    bad_board = oxml.replace('<board_name>A5S27GLY</board_name>', '<board_name>A5S27GLZ</board_name>')
    cases = [
        # (name, package bytes, --expect, substring of a FAIL line that must appear)
        ('extra partition file_id 3 (RECOVERY, fw0_rec)', lambda: pack(
            [('TEMP.bin', temp), ('recovery.bin', fake_rec)],
            _add_partition(oxml, _xml_block('recovery.bin', 'RECOVERY', 'fw0_rec', 3, fake_rec))), 'patched', 'file_id 1/2/3'),
        ('extra partition file_id 1 (BOOT, stock mbrec.bin)', lambda: add_stock_part('mbrec.bin'), 'patched', 'file_id 1/2/3'),
        ('extra partition file_id 2 (SYS_PARAM, stock param.bin)', lambda: add_stock_part('param.bin'), 'patched', 'file_id 1/2/3'),
        ('extra resource partition file_id 20 (stock sdfs_k.bin)', lambda: add_stock_part('sdfs_k.bin'), 'patched', 'whitelist {254}'),
        ('extra AOTA file not listed in ota.xml', lambda: pack([('TEMP.bin', temp), ('extra.bin', bytes(0x200))]), 'patched',
         'exactly [ota.xml, TEMP.bin]'),
        ('TEMP partition relabelled file_id 4', lambda: pack([('TEMP.bin', temp)], oxml.replace('<file_id>254<', '<file_id>4<')),
         'patched', 'whitelist {254}'),
        ('partitionsNum 2 with one partition block', lambda: pack([('TEMP.bin', temp)], oxml.replace('<partitionsNum>1<', '<partitionsNum>2<')),
         'patched', 'partitionsNum'),
        ('outer data byte flipped, no CRC fixed', lambda: flip(P, len(P) // 2), 'patched', 'data crc32'),
        ('version block byte changed, header CRC not fixed', lambda: flip(P, 0x80), 'patched', 'header crc32'),
        ('inner app.bin ACTH data_size == 0 (sums recomputed)', app_zero_size, 'patched', 'data_size'),
        ('wrong board_name in outer ota.xml', lambda: pack([('TEMP.bin', temp)], bad_board), 'patched', 'board_name == A5S27GLY'),
        ('wrong board_name in the outer version block (header CRC fixed)', lambda: pack([('TEMP.bin', temp)], ver=bytes(ver_bad)),
         'patched', 'version block board_name'),
        ('wrong board_name in inner ota.xml', lambda: with_inner(ixml=ix['ota.xml'].decode().replace('A5S27GLY', 'A5S27GLZ')),
         'patched', 'inner ota.xml: firmware_version'),
        ('inner sdfs.bin byte changed', lambda: with_inner(sdfs=flip(ix['sdfs.bin'], 0x100)), 'patched', 'sdfs.bin byte-identical'),
        ('stock code byte in app.bin changed (ACTH sums recomputed)', app_stock_byte, 'patched', 'in the stock range only'),
        ('version label back at stock 1.77.1 (ACTH sums recomputed)', app_version('1'), 'patched', 'version string'),
        ('version label 1.77.5 (ACTH sums recomputed)', app_version('5'), 'patched', 'version string'),
        ('patched TEMP-only package checked as a stock rollback', lambda: P, 'stock', 'byte-identical'),
        ('stock rollback TEMP-only package checked as patched', lambda: R, 'patched', 'differs from stock'),
        ('4-partition package checked as TEMP-only', lambda: open(a.patched, 'rb').read() if a.patched else pack(
            [('TEMP.bin', temp), ('sdfs_k.bin', sx['sdfs_k.bin'])], _add_partition(oxml, stock_block('sdfs_k.bin'))),
         'patched', 'exactly [ota.xml, TEMP.bin]'),
    ]
    fails = 0

    def run(path, expect, extra=()):
        cmd = [a.python, '-I', os.path.join(HERE, 'validate_ota.py'), '--stock', a.stock, '--patched', path,
               '--temp-only', '--expect', expect] + list(extra)
        return subprocess.run(cmd, capture_output=True, text=True)

    for name, make, expect, want in cases:
        p = os.path.join(d, 'temp_only_variant.bin')
        open(p, 'wb').write(make())
        r = run(p, expect)
        failed = [ln for ln in r.stdout.splitlines() if ln.startswith('FAIL')]
        ok = r.returncode == 1 and any(want in ln for ln in failed)
        fails += not ok
        print(('PASS ' if ok else 'FAIL ') + 'rejected (temp-only): ' + name + '  [' + '; '.join(ln[5:70] for ln in failed[:2]) + ']')
        os.remove(p)
    for path, expect in ((a.temp_only_rollback, 'stock'), (a.temp_only_patched, 'patched')):
        r = run(path, expect, ['--blob', a.blob] if a.blob and expect == 'patched' else [])
        ok = r.returncode == 0
        fails += not ok
        print(('PASS ' if ok else 'FAIL ') + 'accepted (temp-only, %s): %s  [%s]' % (expect, os.path.basename(path), r.stdout.splitlines()[-1]))
    print('test_validator --temp-only:', 'ALL PASS (%d cases)' % (len(cases) + 2) if not fails else '%d FAILED' % fails)
    return fails


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--stock', required=True)
    ap.add_argument('--patched', help='4-partition patched package (default mode; with --temp-only-*: used as a negative)')
    ap.add_argument('--work', required=True)
    ap.add_argument('--python', default=sys.executable)
    ap.add_argument('--temp-only-rollback', help='TEMP-only stock rollback package: run the TEMP-only tests')
    ap.add_argument('--temp-only-patched', help='TEMP-only patched package: run the TEMP-only tests')
    ap.add_argument('--blob', help='linked blob, passed to the validator for the patched positive control')
    a = ap.parse_args()
    if a.temp_only_rollback or a.temp_only_patched:
        if not (a.temp_only_rollback and a.temp_only_patched):
            ap.error('--temp-only-rollback and --temp-only-patched go together')
        d = os.path.join(a.work, 'negtest')
        os.makedirs(d, exist_ok=True)
        sys.exit(1 if temp_only_tests(a, d) else 0)
    if not a.patched:
        ap.error('--patched is required')
    good = open(a.patched, 'rb').read()
    outer, inner = unpack(good)
    app = dict(inner['entries'])['app.bin']
    hi = VA + 0x200 + struct.unpack_from('<I', app, 0x18)[0]
    d = os.path.join(a.work, 'negtest')
    os.makedirs(d, exist_ok=True)

    def variant_app(mut, fix_acth=True, fix_inner_xml=True):
        x = bytearray(app)
        mut(x)
        if fix_acth:
            L.acth_fix(x)
        return repack(outer, inner, bytes(x), fix_inner_xml)

    def flip_outer(b):
        b = bytearray(b)
        b[len(b) // 2] ^= 1
        return bytes(b)

    def wrong_img_chksum(x):
        struct.pack_into('<I', x, 0x1c, (struct.unpack_from('<I', x, 0x1c)[0] + 1) & 0xffffffff)
        struct.pack_into('<I', x, 0x20, 0)
        struct.pack_into('<I', x, 0x20, L.nsum32(bytes(x[:0x200])))

    def retarget(x):
        retarget_movw_movt(x, 0x102dee80, hi, 0x102414ab, 0x10100001)  # JsVM::newObject -> somewhere else

    def mmio(x):
        retarget_const(x, 0x102dee80, hi, 0x40020400, 0x40001004)  # TRNG ctrl -> clock-enable register

    def xor(off):
        def f(x):
            x[off] ^= 1
        return f

    cases = [
        ('outer byte flipped, no CRC fixed', lambda: flip_outer(good), 'crc32'),
        ('stock code byte changed, every checksum and CRC recomputed', lambda: variant_app(xor(0x1000)), 'vs stock only'),
        ('ksdfs record byte changed, checksums recomputed', lambda: variant_app(xor(0x2ded50)), 'ksdfs record'),
        ('img_chksum off by one, hdr_chksum and all CRCs consistent', lambda: variant_app(wrong_img_chksum, fix_acth=False), 'img_chksum'),
        ('blob call constant (MOVW/MOVT) retargeted to a non-allow-listed firmware address', lambda: variant_app(retarget), 'allow-listed'),
        ('blob peripheral constant retargeted from the TRNG to another register (CMU)', lambda: variant_app(mmio), 'peripheral addresses'),
        ('system.test.require pointed back into stock code', lambda: variant_app(lambda x: struct.pack_into('<I', x, 0x26e1a8, 0x1023ee2d)), 'inside the appended blob'),
        ('version label left at stock 1.77.1 (default expects 1.77.0)', lambda: variant_app(lambda x: x.__setitem__(0x27f4cf, ord('1'))), 'version string'),
        ('version label set to 1.77.9', lambda: variant_app(lambda x: x.__setitem__(0x27f4cf, ord('9'))), 'version string'),
        ('product number 88216 -> 88217 in the version string', lambda: variant_app(lambda x: x.__setitem__(0x27f4d5, ord('7'))), 'version string'),
        ('inner ota.xml left stale after an app.bin change (dir CRCs recomputed)', lambda: variant_app(lambda x: x.__setitem__(x.index(b'gxws-0.1') + 7, ord('2')), fix_inner_xml=False), 'inner ota.xml app.bin'),
    ]
    fails = 0
    for name, make, expect in cases:
        p = os.path.join(d, 'variant.bin')
        open(p, 'wb').write(make())
        r = subprocess.run([a.python, '-I', os.path.join(HERE, 'validate_ota.py'), '--stock', a.stock, '--patched', p],
                           capture_output=True, text=True)
        failed = [ln for ln in r.stdout.splitlines() if ln.startswith('FAIL')]
        ok = r.returncode == 1 and any(expect in ln for ln in failed)
        fails += not ok
        print(('PASS ' if ok else 'FAIL ') + 'rejected: ' + name + '  [' + '; '.join(ln[5:70] for ln in failed[:3]) + ']')
        os.remove(p)
    # positive control: the stock-set variant (mbrec/param kept, byte-identical) must pass
    p = os.path.join(d, 'keep_boot_param.bin')
    oent = list(outer['entries'])
    so = L.aota_unpack(open(a.stock, 'rb').read())
    sx = dict(so['entries'])
    ox = dict(oent)['ota.xml'].decode()
    sxml = sx['ota.xml'].decode()
    tail = sxml[L.xml_block_for(sxml, 'mbrec.bin').start():L.xml_block_for(sxml, 'param.bin').end()]
    ox = ox.replace('\t</partitions>', tail + '\t</partitions>').replace('<partitionsNum>4<', '<partitionsNum>6<')
    oent = [(n, ox.encode() if n == 'ota.xml' else b) for n, b in oent] + [('mbrec.bin', sx['mbrec.bin']), ('param.bin', sx['param.bin'])]
    open(p, 'wb').write(L.aota_pack(oent, outer['flag'], outer['ver_block']))
    r = subprocess.run([a.python, '-I', os.path.join(HERE, 'validate_ota.py'), '--stock', a.stock, '--patched', p],
                       capture_output=True, text=True)
    ok = r.returncode == 0
    fails += not ok
    print(('PASS ' if ok else 'FAIL ') + 'accepted: stock partition set (mbrec/param kept byte-identical)  [' + r.stdout.splitlines()[-1] + ']')
    os.remove(p)
    print('test_validator:', 'ALL PASS (%d cases)' % (len(cases) + 1) if not fails else '%d FAILED' % fails)
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
