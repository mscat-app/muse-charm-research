#!/usr/bin/env python3
"""Build a TEMP-only outer OTA package for the DT Ultra 4 Pro (fw 1.77.1 C191 D2). Build only: this
tool never talks to a watch, a serial port or a USB disk.

A TEMP-only package carries exactly one partition, fw0_temp (file_id 254, TEMP.bin). TEMP.bin holds the
inner AOTA (app.bin -> fw0_sys, sdfs.bin -> fw0_sdfs) that the recovery copies after the reboot. Leaving
out sdfs_a / other_res / sdfs_k / mbrec / param means applying the package never rewrites a live
resource partition, the bootloader or the partition table (recovery plan 0.5 and 1.2).

  temp_only.py --stock STOCK.bin --source-ota SRC.bin --out OUT.bin [--expect-app APP.bin] [--label TEXT]

  --source-ota  an outer OTA whose TEMP.bin is taken byte for byte (never re-encoded):
                the stock OTA itself for the rollback package, or the already-built patched package
  --expect-app  optional: require the inner app.bin of that TEMP.bin to equal this file
                (e.g. WORK/patched/app.bin written by `fwpatch.py build`)

Everything else is derived from the stock OTA: the outer ota.xml keeps the vendor text (CRLF, tabs,
firmware_version block) with every partition block except TEMP removed, partitionsNum = 1 and the TEMP
file_size / orig_size / checksum set to the TEMP.bin used; the AOTA header keeps the stock header flag
and version block (0x40..0x200), and its header / data / directory CRCs are recomputed with the same
algorithm as Actions build_ota_image.py (otalib.aota_pack, which round-trips the stock image exactly).
Writes OUT and OUT.build.json. Deterministic: the same inputs give the same bytes.
"""
import argparse
import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import otalib as L  # noqa: E402
from fwpatch import load_stock, sha256  # noqa: E402

TEMP_FILE, TEMP_FILE_ID = 'TEMP.bin', 254


def build(stock_path, source_path, expect_app=None):
    s = load_stock(stock_path)
    src = open(source_path, 'rb').read()
    so = L.aota_unpack(src)
    sfiles = dict(so['entries'])
    if TEMP_FILE not in sfiles:
        raise SystemExit('source OTA has no TEMP.bin')
    temp = sfiles[TEMP_FILE]
    # the source TEMP.bin must be a valid chain carrying an inner AOTA with app.bin + sdfs.bin
    traw, _ = L.lzma_decode(temp)
    inner = L.aota_unpack(traw)
    ifiles = dict(inner['entries'])
    if [n for n, _ in inner['entries']] != ['ota.xml', 'app.bin', 'sdfs.bin']:
        raise SystemExit('source TEMP.bin: unexpected inner file list')
    if expect_app is not None and ifiles['app.bin'] != open(expect_app, 'rb').read():
        raise SystemExit('source TEMP.bin: inner app.bin differs from %s' % expect_app)
    param_raw, _ = L.lzma_decode(s['files']['param.bin'])
    tpart = [p for p in L.partition_table(param_raw) if p['name'] == 'fw0_temp' and p['file_id'] == TEMP_FILE_ID]
    if len(tpart) != 1 or len(temp) > tpart[0]['size']:
        raise SystemExit('TEMP.bin does not fit fw0_temp')

    # outer ota.xml: stock text, only the TEMP partition left
    oxml = s['files']['ota.xml'].decode()
    for p in L.xml_partitions(oxml):
        if p['file_name'] != TEMP_FILE:
            oxml = L.xml_remove_file(oxml, p['file_name'])
    oxml = L.xml_set_file(oxml, TEMP_FILE, len(temp), len(temp), L.crc32(temp))
    parts = L.xml_partitions(oxml)
    if [(p['type'], p['name'], p['file_id'], p['file_name']) for p in parts] != [('TEMP', 'fw0_temp', TEMP_FILE_ID, TEMP_FILE)]:
        raise SystemExit('ota.xml: TEMP-only edit failed')
    out = L.aota_pack([('ota.xml', oxml.encode()), (TEMP_FILE, temp)], s['outer']['flag'], s['outer']['ver_block'])
    # self-check with the builder's own parser (the independent check is validate_ota.py --temp-only)
    chk = L.aota_unpack(out)
    if [n for n, _ in chk['entries']] != ['ota.xml', TEMP_FILE] or chk['ver_block'] != s['outer']['ver_block']:
        raise SystemExit('self-check failed')
    app = ifiles['app.bin']
    f = L.acth_fields(app)
    rep = dict(out_size=len(out), out_sha256=sha256(out), stock_sha256=sha256(s['ota']),
               source=os.path.abspath(source_path), source_sha256=sha256(src),
               temp=dict(size=hex(len(temp)), crc32=hex(L.crc32(temp)), sha256=sha256(temp),
                         identical_to_stock_temp=temp == s['files'][TEMP_FILE],
                         fw0_temp_free=tpart[0]['size'] - len(temp)),
               app=dict(size=hex(len(app)), img_size=hex(f['img_size']), img_chksum=hex(f['img_chksum']),
                        hdr_chksum=hex(f['hdr_chksum']), sha256=sha256(app), identical_to_stock=app == s['app']),
               sdfs_identical_to_stock=ifiles['sdfs.bin'] == s['ifiles']['sdfs.bin'],
               partitions=[dict(type=p['type'], name=p['name'], file_id=p['file_id'], file_name=p['file_name'])
                           for p in parts],
               aota_files=[n for n, _ in chk['entries']])
    return out, rep


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--stock', required=True)
    ap.add_argument('--source-ota', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--expect-app')
    ap.add_argument('--label', default='')
    a = ap.parse_args()
    ro = os.path.realpath(a.out)
    if ro in (os.path.realpath(a.stock), os.path.realpath(a.source_ota)):
        raise SystemExit('refusing to overwrite an input')
    # vendor-derived output must not land in a publishable source tree
    if any(x in ro + '/' for x in ('/muse-app/', '/muse-charm-research/')):
        raise SystemExit('refusing to write vendor-derived data under %s' % ro)
    out, rep = build(a.stock, a.source_ota, a.expect_app)
    rep = dict(out=os.path.abspath(a.out), label=a.label, **rep)
    os.makedirs(os.path.dirname(ro), exist_ok=True)
    open(a.out, 'wb').write(out)
    open(a.out + '.build.json', 'w').write(json.dumps(rep, indent=1) + '\n')
    print(json.dumps(rep, indent=1))


if __name__ == '__main__':
    main()
