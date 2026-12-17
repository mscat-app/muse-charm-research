#!/usr/bin/env python3
"""Build a patched OTA for the DT Ultra 4 Pro (fw 1.77.1 C191 D2) that exposes the gxws WebSocket
binding + native crypto on the `system.test` JS module. Build only: this tool never talks to a watch,
a serial port or a USB disk.

  fwpatch.py extract --stock OTA --work DIR
      unpack every layer, check stock integrity and that every repack step is byte-exact,
      write DIR/stock/app.bin (+ the other layers) for address verification
  fwpatch.py build --stock OTA --blob blob.bin --map blob.map.json --out OUT.bin --work DIR
      [--keep-boot-param] [--blob-va 0x102dee80]
      append the linked blob to app.bin, repoint system.test's require, fix the ACTH header,
      rebuild inner AOTA -> TEMP.bin (LZMA chunks) -> outer ota.xml -> outer AOTA
  fwpatch.py rollback --stock OTA --out OUT.bin
      the way back: a package with the STOCK content and the same partition set as the patched one
      (mbrec/param left out, so going back never rewrites the bootloader or the partition table either);
      TEMP.bin, sdfs_a/c/k and the version blocks are byte-identical to stock

By default BOOT (mbrec.bin) and SYS_PARAM (param.bin) are left out of the patched OTA, so applying it
can never rewrite the bootloader or the partition table (design section 4). --keep-boot-param keeps
the stock set of 6 partitions (with mbrec/param byte-identical to stock).
"""
import argparse
import hashlib
import json
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import otalib as L  # noqa: E402

STOCK_MD5 = '4e2b1936745b0057e024ee264c0ddc66'
STOCK_APP_SHA1 = 'fe1582d317ffc8c7f7d768ab2d76fc0ddbb7c27d'
VA_BASE = 0x10000000
# JsModule::Data record of "system.test" in app.bin: {const char *name; JsValue (*require)(JsVM&)}
SYSTEST_REC = 0x26e1a4
SYSTEST_NAME, SYSTEST_INIT = 0x102ccc68, 0x1023ee2d
# Version label (see private_notes version_check): the watch's only version string. WearPro shows its first
# three fields ("1.77.1") and offers the official update when the server's V1.77.1 is newer. Lowering the patch
# field to 0 lets WearPro bring the watch back to stock with an ordinary update. 88216 (PRODUCT_MATCH_NUM) stays.
VERSION_STR = 0x27f4ca
VERSION_STOCK, VERSION_LOWERED = b'1.77.1.88216R\0', b'1.77.0.88216R\0'
SDFS_PROBE_END = 0x2dee80  # 0x2ded44..0x2dee80 holds the 'ksdfs' record the runtime reads at a fixed VA

# Optional in-place patches inside the stock range (2026-12-17, private_notes).
# Each entry: file offset in app.bin, the stock bytes (checked), the new bytes. Off by default; the
# validator (validate_ota.py --expect-feature NAME) keeps its own copy of this table.
FEATURES = {
    # 'alwayson': the Settings screen-timeout "always" (0xff) is no longer replaced by 15 s while the
    # charger is connected (a private note). Five halfwords; each sits before a cmp/cbz, so flags do not leak.
    'alwayson': (
        (0x087bea, b'\x12\x78', b'\x00\x22'),   # ClockTimeoutScreen::onPostEvent: ldrb r2,[r2] -> movs r2,#0
        (0x024bb0, b'\x1b\x78', b'\x00\x23'),   # setting changed from the phone: ldrb r3,[r3] -> movs r3,#0
        (0x0285ee, b'\x5e\xd0', b'\x5e\xe0'),   # charger plugged event: beq -> b (always the unplug/restore path)
        (0x0283d6, b'\x0b\xd1', b'\x0b\xe0'),   # battery event while charging: bne -> b (skip)
        (0x0e6226, b'\x2b\x78', b'\x00\x23'),   # boot registerInfo: ldrb r3,[r5] -> movs r3,#0
    ),
    # 'heap900k': JS heap limit (JS_SetMemoryLimit literal, only pc-relative user ldr r1 at 0x1015ac1c)
    # 768000 -> 921600 (a private note). Experimental: the pools are shared with textures.
    'heap900k': (
        (0x15adb0, (768000).to_bytes(4, 'little'), (921600).to_bytes(4, 'little')),
    ),
}


def apply_features(d, names):
    for n in names:
        for off, old, new in FEATURES[n]:
            if bytes(d[off:off + len(old)]) != old:
                raise SystemExit('feature %s: stock bytes at %#x not as expected' % (n, off))
            d[off:off + len(new)] = new


def sha256(b):
    return hashlib.sha256(b).hexdigest()


def load_stock(path):
    ota = open(path, 'rb').read()
    if hashlib.md5(ota).hexdigest() != STOCK_MD5:
        raise SystemExit('stock OTA md5 mismatch: this tool only knows fw 1.77.1 C191 D2')
    outer = L.aota_unpack(ota)
    files = dict(outer['entries'])
    temp_raw, chunks = L.lzma_decode(files['TEMP.bin'])
    inner = L.aota_unpack(temp_raw)
    ifiles = dict(inner['entries'])
    app = ifiles['app.bin']
    if hashlib.sha1(app).hexdigest() != STOCK_APP_SHA1:
        raise SystemExit('stock app.bin sha1 mismatch')
    return dict(ota=ota, outer=outer, files=files, temp_raw=temp_raw, chunks=chunks, inner=inner, ifiles=ifiles, app=app)


def roundtrip(s):
    """Every repack step must reproduce the stock bytes exactly before we trust it with a patch."""
    res = {}
    res['outer_aota'] = L.aota_pack(s['outer']['entries'], s['outer']['flag'], s['outer']['ver_block']) == s['ota']
    res['temp_lzma_chunks'] = L.lzma_encode(s['temp_raw']) == s['files']['TEMP.bin']
    res['inner_aota'] = L.aota_pack(s['inner']['entries'], s['inner']['flag'], s['inner']['ver_block']) == s['temp_raw']
    a = bytearray(s['app'])
    L.acth_fix(a)
    res['acth_checksums'] = bytes(a) == s['app']
    return res


def cmd_extract(a):
    s = load_stock(a.stock)
    rt = roundtrip(s)
    d = os.path.join(a.work, 'stock')
    os.makedirs(d, exist_ok=True)
    for n, b in s['files'].items():
        open(os.path.join(d, 'outer_' + n), 'wb').write(b)
    for n, b in s['ifiles'].items():
        open(os.path.join(d, n), 'wb').write(b)
    open(os.path.join(d, 'temp_raw.bin'), 'wb').write(s['temp_raw'])
    param_raw, _ = L.lzma_decode(s['files']['param.bin'])
    open(os.path.join(d, 'param_raw.bin'), 'wb').write(param_raw)
    print(json.dumps(dict(roundtrip=rt, temp_chunks=len(s['chunks']), app_sha1=hashlib.sha1(s['app']).hexdigest(),
                          work=d), indent=1))
    if not all(rt.values()):
        raise SystemExit('round trip FAILED')


def patch_app(app, blob, entry, blob_va, lower_version=True, features=()):
    d = bytearray(app)
    if bytes(d[VERSION_STR:VERSION_STR + len(VERSION_STOCK)]) != VERSION_STOCK:
        raise SystemExit('version string not as expected at %#x' % VERSION_STR)
    apply_features(d, features)
    if lower_version:
        d[VERSION_STR:VERSION_STR + len(VERSION_LOWERED)] = VERSION_LOWERED
    off = blob_va - VA_BASE
    if off != len(d) or off != SDFS_PROBE_END:
        raise SystemExit('blob must be appended at the current end of app.bin (%#x)' % len(d))
    if not (blob_va <= entry < blob_va + len(blob)) or not entry & 1:
        raise SystemExit('entry must be a Thumb address inside the blob')
    name, init = struct.unpack_from('<II', d, SYSTEST_REC)
    if (name, init) != (SYSTEST_NAME, SYSTEST_INIT):
        raise SystemExit('system.test record not as expected')
    d += blob
    while len(d) % 4:
        d.append(0)
    img_end = len(d)
    while len(d) % 512:
        d.append(0)
    struct.pack_into('<I', d, SYSTEST_REC + 4, entry)
    hs = struct.unpack_from('<H', d, 0x24)[0]
    struct.pack_into('<I', d, 0x18, img_end - hs)
    L.acth_fix(d)
    return bytes(d)


def cmd_build(a):
    s = load_stock(a.stock)
    rt = roundtrip(s)
    if not all(rt.values()):
        raise SystemExit('round trip FAILED: %r' % rt)
    blob = open(a.blob, 'rb').read()
    m = json.load(open(a.map))
    blob_va = int(a.blob_va, 16)
    if int(m['_base'], 16) != blob_va or int(m['_size'], 16) != len(blob):
        raise SystemExit('blob map does not match blob/base')
    entry = int(m['gxws_module_init'], 16)
    param_raw, _ = L.lzma_decode(s['files']['param.bin'])
    parts = {p['name']: p for p in L.partition_table(param_raw) if p['file_id'] == 4}
    sys_part = parts['fw0_sys']

    features = sorted(set(a.feature or ()))
    app2 = patch_app(s['app'], blob, entry, blob_va, lower_version=not a.keep_version, features=features)
    if len(app2) > sys_part['size']:
        raise SystemExit('patched app.bin does not fit fw0_sys')

    # inner AOTA: app.bin replaced, ota.xml updated, sdfs.bin unchanged
    ixml = s['ifiles']['ota.xml'].decode()
    ixml = L.xml_set_file(ixml, 'app.bin', len(app2), len(app2), L.crc32(app2))
    ient = [(n, ixml.encode() if n == 'ota.xml' else app2 if n == 'app.bin' else b) for n, b in s['inner']['entries']]
    temp_raw2 = L.aota_pack(ient, s['inner']['flag'], s['inner']['ver_block'])
    temp2 = L.lzma_encode(temp_raw2)
    temp_part = [p for p in L.partition_table(param_raw) if p['name'] == 'fw0_temp'][0]
    if len(temp2) > temp_part['size']:
        raise SystemExit('TEMP.bin does not fit fw0_temp')

    # outer
    oxml = s['files']['ota.xml'].decode()
    oxml = L.xml_set_file(oxml, 'TEMP.bin', len(temp2), len(temp2), L.crc32(temp2))
    omit = [] if a.keep_boot_param else ['mbrec.bin', 'param.bin']
    for n in omit:
        oxml = L.xml_remove_file(oxml, n)
    oent = []
    for n, b in s['outer']['entries']:
        if n in omit:
            continue
        oent.append((n, oxml.encode() if n == 'ota.xml' else temp2 if n == 'TEMP.bin' else b))
    out = L.aota_pack(oent, s['outer']['flag'], s['outer']['ver_block'])

    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    open(a.out, 'wb').write(out)
    wd = os.path.join(a.work, 'patched')
    os.makedirs(wd, exist_ok=True)
    open(os.path.join(wd, 'app.bin'), 'wb').write(app2)
    open(os.path.join(wd, 'inner_ota.xml'), 'w').write(ixml)
    open(os.path.join(wd, 'outer_ota.xml'), 'w').write(oxml)
    f = L.acth_fields(app2)
    rep = dict(out=os.path.abspath(a.out), out_size=len(out), out_sha256=sha256(out),
               stock_sha256=sha256(s['ota']), roundtrip=rt,
               blob=dict(va=hex(blob_va), size=len(blob), sha256=sha256(blob), entry=hex(entry)),
               app=dict(size=hex(len(app2)), img_size=hex(f['img_size']), img_chksum=hex(f['img_chksum']),
                        hdr_chksum=hex(f['hdr_chksum']), crc32=hex(L.crc32(app2)), sha256=sha256(app2),
                        free_in_fw0_sys=sys_part['size'] - len(app2)),
               temp=dict(size=hex(len(temp2)), crc32=hex(L.crc32(temp2)), fw0_temp_free=temp_part['size'] - len(temp2)),
               omitted=omit, partitions=[p['file_name'] for p in L.xml_partitions(oxml)])
    if features:   # only then: the default build's report stays byte-identical
        rep['features'] = {n: [dict(off=hex(o), va=hex(VA_BASE + o), old=b.hex(), new=c.hex()) for o, b, c in FEATURES[n]]
                           for n in features}
    open(a.out + '.build.json', 'w').write(json.dumps(rep, indent=1) + '\n')
    print(json.dumps(rep, indent=1))


def cmd_rollback(a):
    s = load_stock(a.stock)
    oxml = s['files']['ota.xml'].decode()
    omit = ['mbrec.bin', 'param.bin']
    for n in omit:
        oxml = L.xml_remove_file(oxml, n)
    oent = [(n, oxml.encode() if n == 'ota.xml' else b) for n, b in s['outer']['entries'] if n not in omit]
    out = L.aota_pack(oent, s['outer']['flag'], s['outer']['ver_block'])
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    open(a.out, 'wb').write(out)
    rep = dict(out=os.path.abspath(a.out), out_size=len(out), out_sha256=sha256(out), stock_sha256=sha256(s['ota']),
               content='stock (TEMP.bin, sdfs_a/c/k byte-identical; version blocks unchanged)', omitted=omit,
               partitions=[p['file_name'] for p in L.xml_partitions(oxml)])
    open(a.out + '.build.json', 'w').write(json.dumps(rep, indent=1) + '\n')
    print(json.dumps(rep, indent=1))


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    e = sub.add_parser('extract')
    e.add_argument('--stock', required=True)
    e.add_argument('--work', required=True)
    b = sub.add_parser('build')
    b.add_argument('--stock', required=True)
    b.add_argument('--blob', required=True)
    b.add_argument('--map', required=True)
    b.add_argument('--out', required=True)
    b.add_argument('--work', required=True)
    b.add_argument('--blob-va', default='0x102dee80')
    b.add_argument('--keep-boot-param', action='store_true')
    b.add_argument('--keep-version', action='store_true',
                   help='keep the stock version string 1.77.1 (default: label the build 1.77.0 so WearPro offers '
                        'the official V1.77.1 as an update)')
    b.add_argument('--feature', action='append', choices=sorted(FEATURES),
                   help='extra pinned in-place patch inside the stock range (repeatable); default none')
    r = sub.add_parser('rollback')
    r.add_argument('--stock', required=True)
    r.add_argument('--out', required=True)
    a = ap.parse_args()
    if os.path.abspath(a.stock) == os.path.abspath(getattr(a, 'out', '') or '/nonexistent'):
        raise SystemExit('refusing to overwrite the stock OTA')
    # vendor-derived output (patched images, extracted layers) must not land in a publishable source tree
    for p in (getattr(a, 'out', None), getattr(a, 'work', None)):
        rp = os.path.realpath(p) if p else ''
        if any(x in rp + '/' for x in ('/muse-app/', '/muse-charm-research/')):
            raise SystemExit('refusing to write vendor-derived data under %s' % rp)
    {'extract': cmd_extract, 'build': cmd_build, 'rollback': cmd_rollback}[a.cmd](a)


if __name__ == '__main__':
    main()
