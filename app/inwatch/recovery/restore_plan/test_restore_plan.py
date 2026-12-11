#!/usr/bin/env python3
"""Unit tests for the dry-run restore planner. Standard library only; every dump is synthesised at test time.

Optional cross-checks against real local files (skipped unless the environment variable is set):
  RESTORE_PLAN_PARAM_RAW      path to DT's param_raw.bin    -> DT_REFERENCE_LAYOUT equals the real table
  RESTORE_PLAN_SDK_XML_DIR    directory with SDK *firmware.xml -> embedded template fingerprints are right
"""
from __future__ import annotations

import ast
import contextlib
import glob
import hashlib
import io
import json
import os
import random
import struct
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import acpt  # noqa: E402
import manifest  # noqa: E402
import restore_plan as rp  # noqa: E402
from acpt import DT_REFERENCE_LAYOUT, PlanError, build_acpt  # noqa: E402

DUMP_LEN = 0x480000
APP_LEN = 0x20000          # synthetic app.bin length (the real one is 0x2dee80)


def make_app(rng: random.Random, data_size: int = APP_LEN - 0x300, corrupt: bool = False) -> bytes:
    app = bytearray(rng.randbytes(APP_LEN))
    app[0:8] = b'ACTHHTCA'
    struct.pack_into('<I', app, 0x18, data_size)
    struct.pack_into('<H', app, 0x24, 0x200)
    ns = lambda b: (~sum(struct.unpack('<%dI' % (len(b) // 4), b))) & 0xffffffff
    struct.pack_into('<I', app, 0x1c, ns(bytes(app[0x200:0x200 + data_size])) if data_size else 0)
    struct.pack_into('<I', app, 0x20, 0)
    struct.pack_into('<I', app, 0x20, ns(bytes(app[:0x200])))
    if corrupt:
        app[0x400] ^= 0xFF
    return bytes(app)


def layout_with(**changes):
    """DT layout with per-index replacements: changes = {'i8': tuple, ...}."""
    rows = [list(r) for r in DT_REFERENCE_LAYOUT]
    for k, v in changes.items():
        idx, field = k.split('_', 1) if '_' in k else (k, None)
        i = int(idx[1:])
        if field is None:
            rows[i] = list(v)
        else:
            rows[i][{'off': 6, 'size': 7, 'foff': 8, 'st': 4}[field]] = v
    return [tuple(r) for r in rows]


class Fixture:
    """Builds dumps + manifests inside a temp dir."""

    def __init__(self, tmp: str):
        self.tmp = tmp
        rng = random.Random(1234)
        self.base = bytearray(rng.randbytes(DUMP_LEN))
        self.app = make_app(rng)
        self.put_acpt(self.base, build_acpt(DT_REFERENCE_LAYOUT))
        self.put_acpt(self.base, build_acpt(DT_REFERENCE_LAYOUT), 0x18000)
        self.base[0xd2000:0xd2000 + 0x2ee000] = b'\xff' * 0x2ee000
        self.base[0xd2000:0xd2000 + len(self.app)] = self.app
        self.app_path = self.write('app.bin', self.app)
        self.sdfs = bytes(self.base[0x3c0000:0x3c0000 + 0xea40])
        self.sdfs_path = self.write('sdfs.bin', self.sdfs)
        self.n = 0

    @staticmethod
    def put_acpt(buf: bytearray, table: bytes, at: int = 0x10000):
        buf[at:at + 0x8000] = b'\0' * 0x8000
        buf[at:at + len(table)] = table

    def write(self, name: str, data: bytes) -> str:
        p = os.path.join(self.tmp, name)
        with open(p, 'wb') as f:
            f.write(data)
        return p

    def dump(self, data=None, ranges=None, mutate_manifest=None):
        """Write a dump + manifest; returns (manifest_path, dump_path)."""
        self.n += 1
        data = bytes(self.base if data is None else data)
        dname = 'dump%d.bin' % self.n
        dpath = self.write(dname, data)
        m = manifest.make_manifest(data, dname, ranges or [(0, len(data), 0)],
                                   source=dict(tool='synthetic-test', storage='emmc', is_sub=1))
        if mutate_manifest:
            mutate_manifest(m)
        mpath = os.path.join(self.tmp, 'dump%d.manifest.json' % self.n)
        with open(mpath, 'w') as f:
            json.dump(m, f)
        return mpath, dpath


class PlannerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._td = tempfile.TemporaryDirectory()
        cls.fx = Fixture(cls._td.name)
        cls.m, cls.d = cls.fx.dump()

    @classmethod
    def tearDownClass(cls):
        cls._td.cleanup()

    def assertCode(self, code, fn, *a, **kw):
        with self.assertRaises(PlanError) as cm:
            fn(*a, **kw)
        self.assertEqual(cm.exception.code, code, str(cm.exception))
        return cm.exception

    # ------------------------------------------------------------------ reference / ACPT basics
    def test_reference_table_crc_matches_plan(self):
        t = build_acpt(DT_REFERENCE_LAYOUT)
        self.assertEqual(struct.unpack_from('<I', t, 0x2e4)[0], 0x6250FCAA)
        tbl = acpt.parse_acpt(t)
        self.assertEqual(len(tbl.entries), 22)
        self.assertEqual(acpt.compare_to_reference(tbl), [])
        self.assertEqual([g[0] for g in acpt.gaps(tbl.entries)],
                         ['gap_0x00000000_0x00008000', 'gap_0x003f0000_0x00400000'])
        names = [e.name for e in tbl.entries]
        self.assertEqual(len(set(names)), 22)
        for n in ('fw0_sys', 'fw0_sdfs', 'nvram_factory', 'nvram_factory_rw', 'nvram_user', 'sdfs_a', 'sdfs_k'):
            self.assertIn(n, names)

    @unittest.skipUnless(os.environ.get('RESTORE_PLAN_PARAM_RAW'), 'RESTORE_PLAN_PARAM_RAW not set')
    def test_real_param_raw_equals_reference(self):
        with open(os.environ['RESTORE_PLAN_PARAM_RAW'], 'rb') as fh:
            raw = fh.read()
        tbl = acpt.parse_acpt(raw)
        self.assertEqual(acpt.compare_to_reference(tbl), [])
        self.assertEqual(tbl.table_bytes, build_acpt(DT_REFERENCE_LAYOUT))

    # ------------------------------------------------------------------ default plan
    def test_default_plan(self):
        out = os.path.join(self.fx.tmp, 'plan_default.json')
        with contextlib.redirect_stdout(io.StringIO()) as so:
            rc = rp.main(['plan', '--manifest', self.m, '--dump', self.d, '--json', out])
        self.assertEqual(rc, 0)
        text = so.getvalue()
        self.assertIn('DRY-RUN', text)
        self.assertIn('0x000d2000', text)
        with open(out) as f:
            plan = json.load(f)
        self.assertTrue(plan['dry_run'])
        self.assertEqual([e['partition'] for e in plan['entries']], ['fw0_sys'])
        e = plan['entries'][0]
        self.assertEqual((e['emmc_address'], e['length'], e['lba'], e['sectors']),
                         (0xd2000, 0x2ee000, 0xd2000 // 512, 0x2ee000 // 512))
        self.assertEqual(e['source_file'], os.path.abspath(self.d))
        self.assertEqual(e['source_offset'], 0xd2000)
        self.assertEqual(e['sha256'], hashlib.sha256(bytes(self.fx.base[0xd2000:0x3c0000])).hexdigest())
        self.assertFalse(e['irreplaceable'])
        self.assertEqual(e['action'], rp.ACTION)
        self.assertEqual(plan['acpt']['crc32'], '6250fcaa')
        self.assertEqual(plan['acpt']['fw1_para'], 'identical')
        self.assertTrue(plan['checks']['fw0_sys_acth']['ok'])
        # entries match the dump ACPT exactly
        ref = {acpt.canonical_name(r[2], r[3]): (r[6], r[7]) for r in DT_REFERENCE_LAYOUT}
        for x in plan['entries']:
            self.assertEqual((x['emmc_address'], x['length']), ref[x['partition']])
        with open(out) as f:
            raw = f.read()
        for bad in ('clear_history', 'AT+', 'firmware.xml'):
            self.assertNotIn(bad, raw)
        self.assertEqual(plan['plan_sha256'], rp.plan_digest(plan))

    def test_with_sdfs(self):
        plan = rp.build_plan(self.m, self.d, with_sdfs=True)
        self.assertEqual([(e['partition'], e['emmc_address'], e['length']) for e in plan['entries']],
                         [('fw0_sys', 0xd2000, 0x2ee000), ('fw0_sdfs', 0x3c0000, 0x10000)])
        self.assertEqual(plan['entries'][1]['file_id'], 5)
        self.assertTrue(plan['scope']['with_sdfs'])

    def test_param_cross_check(self):
        good = self.fx.write('param_good.bin', build_acpt(DT_REFERENCE_LAYOUT) + b'FVER' + b'\0' * 0x114)
        plan = rp.build_plan(self.m, self.d, param_path=good)
        self.assertTrue(plan['acpt']['param_cross_check']['acpt_identical'])
        other = self.fx.write('param_bad.bin', build_acpt(layout_with(i21_size=0x80000)))
        self.assertCode('PARAM_MISMATCH', rp.build_plan, self.m, self.d, param_path=other)
        badcrc = bytearray(build_acpt(DT_REFERENCE_LAYOUT))
        badcrc[0x20] ^= 1
        p = self.fx.write('param_badcrc.bin', bytes(badcrc))
        self.assertCode('ACPT_CRC', rp.build_plan, self.m, self.d, param_path=p)

    # ------------------------------------------------------------------ refusals / scope
    def test_refusals_without_ack(self):
        for name in sorted(rp.PROTECTED) + ['gap_0x00000000_0x00008000', 'gap_0x003f0000_0x00400000']:
            with self.subTest(name=name):
                self.assertCode('REFUSED_PARTITION', rp.build_plan, self.m, self.d, allow=[name])
                # the ack alone (without the per-partition flag) adds nothing
                plan = rp.build_plan(self.m, self.d, ack=True)
                self.assertEqual([e['partition'] for e in plan['entries']], ['fw0_sys'])

    def test_protected_with_ack(self):
        plan = rp.build_plan(self.m, self.d, allow=['fw0_rec,nvram_user', 'gap_0x003f0000_0x00400000'], ack=True)
        got = {e['partition']: e for e in plan['entries']}
        self.assertEqual(set(got), {'fw0_sys', 'fw0_rec', 'nvram_user', 'gap_0x003f0000_0x00400000'})
        self.assertTrue(got['fw0_rec']['irreplaceable'])
        self.assertEqual((got['fw0_rec']['emmc_address'], got['fw0_rec']['length']), (0x28000, 0x78000))
        self.assertEqual((got['nvram_user']['emmc_address'], got['nvram_user']['length']), (0x440000, 0x40000))
        self.assertEqual(got['gap_0x003f0000_0x00400000']['type'], 'GAP')
        self.assertEqual([e['emmc_address'] for e in plan['entries']],
                         sorted(e['emmc_address'] for e in plan['entries']))

    def test_opt_in_and_unknown(self):
        plan = rp.build_plan(self.m, self.d, allow=['logbuf'])
        self.assertEqual([e['partition'] for e in plan['entries']], ['logbuf', 'fw0_sys'])
        self.assertCode('UNKNOWN_PARTITION', rp.build_plan, self.m, self.d, allow=['nvram_fa'])
        self.assertCode('UNKNOWN_PARTITION', rp.build_plan, self.m, self.d, allow=['fw0_param'])
        # sdfs_a is a real partition but not in the 4.5 MB dump
        self.assertCode('NOT_COVERED', rp.build_plan, self.m, self.d, allow=['sdfs_a'])

    def test_cli_refusal_exit_code(self):
        with contextlib.redirect_stderr(io.StringIO()) as se, contextlib.redirect_stdout(io.StringIO()):
            rc = rp.main(['plan', '--manifest', self.m, '--dump', self.d, '--allow-partition', 'nvram_factory'])
        self.assertEqual(rc, rp.EXIT_REFUSED)
        self.assertIn('REFUSED_PARTITION', se.getvalue())

    # ------------------------------------------------------------------ ACPT failures
    def test_acpt_crc_failure(self):
        d = bytearray(self.fx.base)
        d[0x10000 + 0x10 + 8 * 24 + 12] ^= 0x01         # fw0_sys offset byte, CRC left stale
        m, p = self.fx.dump(d)
        self.assertCode('ACPT_CRC', rp.build_plan, m, p)

    def test_acpt_missing(self):
        d = bytearray(self.fx.base)
        d[0x10000:0x10004] = b'\xff\xff\xff\xff'
        m, p = self.fx.dump(d)
        self.assertCode('ACPT_FORMAT', rp.build_plan, m, p)

    def test_overlapping_entries(self):
        d = bytearray(self.fx.base)
        self.fx.put_acpt(d, build_acpt(layout_with(i9_off=0x3b0000, i9_foff=0x3b0000)))
        m, p = self.fx.dump(d)
        self.assertCode('ACPT_OVERLAP', rp.build_plan, m, p)

    def test_out_of_range_entry(self):
        d = bytearray(self.fx.base)
        self.fx.put_acpt(d, build_acpt(layout_with(i21_off=0xFFFFF000, i21_foff=0xFFFFF000, i21_size=0x2000)))
        m, p = self.fx.dump(d)
        self.assertCode('ACPT_RANGE', rp.build_plan, m, p)
        self.assertCode('ACPT_RANGE', rp.build_plan, self.m, self.d, emmc_size=0xd000000)

    def test_misaligned_and_wrong_storage(self):
        d = bytearray(self.fx.base)
        self.fx.put_acpt(d, build_acpt(layout_with(i6_size=0x2001)))
        m, p = self.fx.dump(d)
        self.assertCode('ACPT_ENTRY', rp.build_plan, m, p)
        d = bytearray(self.fx.base)
        self.fx.put_acpt(d, build_acpt(layout_with(i8_st=0)))
        m, p = self.fx.dump(d)
        self.assertCode('ACPT_ENTRY', rp.build_plan, m, p)

    def test_layout_mismatch(self):
        d = bytearray(self.fx.base)
        self.fx.put_acpt(d, build_acpt(layout_with(i21_size=0x80000)))
        m, p = self.fx.dump(d)
        self.assertCode('LAYOUT_MISMATCH', rp.build_plan, m, p)

    def test_fw1_para(self):
        d = bytearray(self.fx.base)
        d[0x18000:0x20000] = b'\xff' * 0x8000
        m, p = self.fx.dump(d)
        self.assertTrue(rp.build_plan(m, p)['acpt']['fw1_para'].startswith('no valid ACPT'))
        d = bytearray(self.fx.base)
        self.fx.put_acpt(d, build_acpt(layout_with(i21_size=0x80000)), 0x18000)
        m, p = self.fx.dump(d)
        self.assertCode('PARA_MISMATCH', rp.build_plan, m, p)

    # ------------------------------------------------------------------ manifest failures
    def test_manifest_sha_mismatch(self):
        m, p = self.fx.dump()
        with open(p, 'r+b') as f:
            f.seek(0x200000)
            b = f.read(1)
            f.seek(0x200000)
            f.write(bytes([b[0] ^ 1]))
        self.assertCode('MANIFEST_SHA', rp.build_plan, m, p)

    def test_adfu_ro_status_verify_unwitnessed(self):
        # optional fields written by adfu_ro: incomplete / failed / unwitnessed data is never planned
        m, p = self.fx.dump(mutate_manifest=lambda mf: mf.update(status='PARTIAL'))
        self.assertCode('MANIFEST_STATUS', rp.build_plan, m, p)
        m, p = self.fx.dump(mutate_manifest=lambda mf: mf.update(verify={'result': 'FAIL', 'checks': []}))
        self.assertCode('MANIFEST_VERIFY', rp.build_plan, m, p)
        m, p = self.fx.dump(mutate_manifest=lambda mf: mf.update(verify='PASS'))
        self.assertCode('MANIFEST_VERIFY', rp.build_plan, m, p)
        m, p = self.fx.dump(mutate_manifest=lambda mf: mf.update(unwitnessed_sectors=['0xd2000']))
        self.assertCode('UNWITNESSED', rp.build_plan, m, p)
        m, p = self.fx.dump(mutate_manifest=lambda mf: mf.update(unwitnessed_sectors=['0x3bfe00']))
        self.assertCode('UNWITNESSED', rp.build_plan, m, p)
        m, p = self.fx.dump(mutate_manifest=lambda mf: mf.update(unwitnessed_sectors=['0xd2001']))
        self.assertCode('MANIFEST_FORMAT', rp.build_plan, m, p)
        # outside every planned span (and outside ACPT reads): accepted
        m, p = self.fx.dump(mutate_manifest=lambda mf: mf.update(
            status='COMPLETE', verify={'result': 'PASS', 'checks': []}, unwitnessed_sectors=['0x3c0000']))
        plan = rp.build_plan(m, p)
        self.assertEqual([e['partition'] for e in plan['entries']], ['fw0_sys'])

    def test_manifest_block_crc_and_passes(self):
        def bad_crc(mf):
            mf['ranges'][0]['block_crc32'][3] = '00000000'
        m, p = self.fx.dump(mutate_manifest=bad_crc)
        self.assertCode('MANIFEST_BLOCK_CRC', rp.build_plan, m, p)

        def one_pass(mf):
            mf['ranges'][0]['read_passes'] = 1
        m, p = self.fx.dump(mutate_manifest=one_pass)
        self.assertCode('MANIFEST_PASSES', rp.build_plan, m, p)

        def differing(mf):
            mf['ranges'][0]['passes_identical'] = False
        m, p = self.fx.dump(mutate_manifest=differing)
        self.assertCode('MANIFEST_PASSES', rp.build_plan, m, p)

        def wrong_format(mf):
            mf['format'] = 'something-else'
        m, p = self.fx.dump(mutate_manifest=wrong_format)
        self.assertCode('MANIFEST_FORMAT', rp.build_plan, m, p)

    def test_manifest_ranges(self):
        # range beyond the file
        def beyond(mf):
            mf['ranges'][0]['length'] = DUMP_LEN + 0x200
        m, p = self.fx.dump(mutate_manifest=beyond)
        self.assertCode('MANIFEST_RANGE', rp.build_plan, m, p)
        # overlapping ranges (eMMC space)
        m, p = self.fx.dump(ranges=[(0, 0x300000, 0), (0x200000, 0x180000, 0x300000)])
        self.assertCode('MANIFEST_OVERLAP', rp.build_plan, m, p)
        # partial dump: fw0_sys not covered
        m, p = self.fx.dump(data=self.fx.base[:0x200000])
        self.assertCode('NOT_COVERED', rp.build_plan, m, p)

    def test_split_ranges_with_offset(self):
        # two ranges, second one stored at a different file offset: fw0_sys must map correctly
        data = bytes(self.fx.base[0x100000:0x480000]) + bytes(self.fx.base[0:0x100000])
        m, p = self.fx.dump(data=data, ranges=[(0x100000, 0x380000, 0), (0, 0x100000, 0x380000)])
        self.assertCode('NOT_COVERED', rp.build_plan, m, p)    # fw0_sys straddles both ranges
        data = bytes(self.fx.base[0xd2000:0x480000]) + bytes(self.fx.base[0:0xd2000])
        m, p = self.fx.dump(data=data, ranges=[(0xd2000, 0x480000 - 0xd2000, 0), (0, 0xd2000, 0x480000 - 0xd2000)])
        plan = rp.build_plan(m, p)
        self.assertEqual(plan['entries'][0]['source_offset'], 0)
        self.assertEqual(plan['entries'][0]['sha256'], hashlib.sha256(bytes(self.fx.base[0xd2000:0x3c0000])).hexdigest())

    def test_input_paths(self):
        self.assertCode('INPUT_PATH', rp.build_plan, self.m, '/dev/null')
        self.assertCode('INPUT_PATH', rp.build_plan, self.m, '/Volumes/none/x.bin')
        self.assertCode('OUTPUT_PATH', rp.safe_output_path, '/dev/null', [])
        self.assertCode('OUTPUT_PATH', rp.safe_output_path, self.d, [self.d])
        # Review fix: case variants (case-insensitive APFS) and symlinks into /dev or /Volumes
        self.assertCode('INPUT_PATH', rp.build_plan, self.m, '/volumes/none/x.bin')
        self.assertCode('INPUT_PATH', rp.build_plan, self.m, '/DEV/null')
        self.assertCode('OUTPUT_PATH', rp.safe_output_path, '/volumes/none/plan.json', [])
        self.assertCode('OUTPUT_PATH', rp.safe_output_path, '/Dev/x', [])
        link = os.path.join(self.fx.tmp, 'link_to_dev_zero.bin')
        if not os.path.lexists(link):
            os.symlink('/dev/zero', link)
        self.assertCode('INPUT_PATH', rp.build_plan, self.m, link)
        self.assertCode('OUTPUT_PATH', rp.safe_output_path, os.path.join(link), [])

    # ------------------------------------------------------------------ template rejection
    def _template_layout(self, name):
        rows = []
        for cname, (off, size) in acpt.SDK_TEMPLATE_TABLES[name].items():
            fid, mir = {'fw0_boot': (1, 0), 'fw1_boot': (1, 1), 'fw0_para': (2, 0), 'fw1_para': (2, 1),
                        'fw0_rec': (3, 0), 'fw0_sys': (4, 0), 'fw0_sdfs': (5, 0), 'nvram_factory': (6, 15),
                        'nvram_factory_rw': (7, 15), 'nvram_user': (8, 15), 'logbuf': (251, 0),
                        'evtbuf': (252, 0), 'coredump': (253, 0)}[cname]
            t = {1: 1, 2: 6, 3: 3, 4: 2}.get(fid, 4)
            rows.append((acpt.expected_raw_name(fid, mir), t, fid, mir, 1, 0, off, size, off))
        return sorted(rows, key=lambda r: r[6])

    def test_template_table_in_dump_rejected(self):
        for name in acpt.SDK_TEMPLATE_TABLES:
            with self.subTest(template=name):
                d = bytearray(self.fx.base)
                self.fx.put_acpt(d, build_acpt(self._template_layout(name)))
                m, p = self.fx.dump(d)
                self.assertCode('TEMPLATE_TABLE', rp.build_plan, m, p)

    def test_template_xml_fed_in_rejected(self):
        xml = ("<?xml version='1.0' encoding='UTF-8'?>\n<firmware>\n\t<partitions>\n\t\t<partition>\n"
               "\t\t\t<address>0x0</address>\n\t\t\t<size>0x8000</size>\n\t\t\t<type>BOOT</type>\n"
               "\t\t\t<name>fw0_boot</name>\n\t\t\t<file_id>1</file_id>\n\t\t\t<mirror_id>0</mirror_id>\n"
               "\t\t</partition>\n\t</partitions>\n</firmware>\n").encode()
        x = self.fx.write('firmware.xml', xml)
        self.assertCode('TEMPLATE_TABLE', rp.build_plan, self.m, self.d, param_path=x)
        m, _ = self.fx.dump()
        self.assertCode('TEMPLATE_TABLE', rp.build_plan, m, x)          # as the dump image
        self.assertCode('TEMPLATE_TABLE', rp.build_plan, x, self.d)     # as the manifest
        # inside the ACPT slot of an otherwise valid dump
        d = bytearray(self.fx.base)
        d[0x10000:0x10000 + len(xml)] = xml
        m, p = self.fx.dump(d)
        self.assertCode('TEMPLATE_TABLE', rp.build_plan, m, p)

    def test_extra_template_xml(self):
        xml = ("<firmware><partitions><partition><address>0xc0000</address><size>0x1000</size>"
               "<name>evtbuf</name><file_id>252</file_id><mirror_id>0</mirror_id></partition>"
               "</partitions></firmware>")
        x = self.fx.write('custom_template.xml', xml.encode())
        d = bytearray(self.fx.base)
        self.fx.put_acpt(d, build_acpt(layout_with(i6_size=0x1000)))
        m, p = self.fx.dump(d)
        self.assertCode('LAYOUT_MISMATCH', rp.build_plan, m, p)
        self.assertCode('TEMPLATE_TABLE', rp.build_plan, m, p, template_xml=[x])
        # the DT dump itself is not flagged by that template
        rp.build_plan(self.m, self.d, template_xml=[x])

    @unittest.skipUnless(os.environ.get('RESTORE_PLAN_SDK_XML_DIR'), 'RESTORE_PLAN_SDK_XML_DIR not set')
    def test_real_sdk_templates(self):
        files = sorted(glob.glob(os.path.join(os.environ['RESTORE_PLAN_SDK_XML_DIR'], '*firmware.xml')))
        self.assertTrue(files)
        for f in files:
            with self.subTest(file=os.path.basename(f)):
                with open(f, encoding='utf-8') as fh:
                    parsed = acpt.parse_firmware_xml_text(fh.read())
                key = 'ats3085s_watch_bootemmc' if 'bootemmc' in f else 'ats3085s_dev_watch_ext_nor'
                for n, pl in acpt.SDK_TEMPLATE_TABLES[key].items():
                    self.assertEqual(parsed.get(n), pl, n)
                self.assertCode('TEMPLATE_TABLE', rp.build_plan, self.m, self.d, param_path=f)
                self.assertTrue(acpt.template_matches(
                    [acpt.Entry(0, 'x', 4, 4, 0, 1, 0, parsed['fw0_sys'][0], parsed['fw0_sys'][1],
                                parsed['fw0_sys'][0])]))

    # ------------------------------------------------------------------ inverse checks
    def test_expect_app(self):
        plan = rp.build_plan(self.m, self.d, expect_app=self.fx.app_path, expect_sdfs=self.fx.sdfs_path)
        ex = {x['partition']: x for x in plan['checks']['expect']}
        self.assertTrue(ex['fw0_sys']['equal'])
        self.assertEqual(ex['fw0_sys']['tail_after_file'], 'all 0xFF')
        self.assertTrue(ex['fw0_sdfs']['equal'])
        other = bytearray(self.fx.app)
        other[0x1000] ^= 1
        p = self.fx.write('app_other.bin', bytes(other))
        e = self.assertCode('EXPECT_MISMATCH', rp.build_plan, self.m, self.d, expect_app=p)
        self.assertIn('0x1000', e.message)
        big = self.fx.write('app_big.bin', b'\0' * (0x2ee000 + 1))
        self.assertCode('EXPECT_MISMATCH', rp.build_plan, self.m, self.d, expect_app=big)

    def test_acth_invalid(self):
        for app in (make_app(random.Random(5), corrupt=True), make_app(random.Random(6), data_size=0)):
            d = bytearray(self.fx.base)
            d[0xd2000:0xd2000 + len(app)] = app
            m, p = self.fx.dump(d)
            self.assertCode('ACTH_INVALID', rp.build_plan, m, p)

    # ------------------------------------------------------------------ verify
    def test_verify_roundtrip_and_tamper(self):
        out = os.path.join(self.fx.tmp, 'plan_v.json')
        plan = rp.build_plan(self.m, self.d, with_sdfs=True, allow=['fw0_rec'], ack=True)
        rp.write_json(out, plan)
        # the plan holds fw0_rec, so verify needs the flags again
        self.assertCode('REFUSED_PARTITION', rp.verify_plan, out, self.m, self.d)
        self.assertCode('REFUSED_PARTITION', rp.verify_plan, out, self.m, self.d, allow=['fw0_rec'])
        self.assertCode('REFUSED_PARTITION', rp.verify_plan, out, self.m, self.d, ack=True)
        fresh = rp.verify_plan(out, self.m, self.d, allow=['fw0_rec'], ack=True)
        self.assertEqual(len(fresh['entries']), 3)
        # edited plan (digest no longer matches)
        bad = dict(plan, entries=[dict(plan['entries'][0], emmc_address=0x8000)] + plan['entries'][1:])
        rp.write_json(out, bad)
        self.assertCode('PLAN_DIGEST', rp.verify_plan, out, self.m, self.d, allow=['fw0_rec'], ack=True)
        # forged plan with a recomputed digest is caught by the fresh derivation
        bad['plan_sha256'] = rp.plan_digest(bad)
        rp.write_json(out, bad)
        self.assertCode('PLAN_STALE', rp.verify_plan, out, self.m, self.d, allow=['fw0_rec'], ack=True)
        # a different dump makes the plan stale
        rp.write_json(out, plan)
        d = bytearray(self.fx.base)
        d[0x3c0000] ^= 1
        m, p = self.fx.dump(d)
        self.assertCode('PLAN_STALE', rp.verify_plan, out, m, p, allow=['fw0_rec'], ack=True)

    def test_verify_forged_irreplaceable_plan_needs_cli_flags(self):
        # Review fix: a hand-made plan whose scope claims the ack (digest recomputed) used to VERIFY.
        out = os.path.join(self.fx.tmp, 'plan_forged.json')
        legit = rp.build_plan(self.m, self.d, allow=['nvram_user', 'fw0_boot'], ack=True)
        forged = rp.build_plan(self.m, self.d)
        forged['scope'] = dict(with_sdfs=False, allow=['nvram_user', 'fw0_boot'], irreplaceable_ack=True)
        forged['entries'] = legit['entries']
        forged['plan_sha256'] = rp.plan_digest(forged)
        rp.write_json(out, forged)
        self.assertCode('REFUSED_PARTITION', rp.verify_plan, out, self.m, self.d)
        self.assertCode('REFUSED_PARTITION', rp.verify_plan, out, self.m, self.d, allow=['nvram_user'], ack=True)
        # entries smuggled in without any scope claim are caught too
        forged['scope'] = dict(with_sdfs=False, allow=[], irreplaceable_ack=False)
        forged['plan_sha256'] = rp.plan_digest(forged)
        rp.write_json(out, forged)
        self.assertCode('REFUSED_PARTITION', rp.verify_plan, out, self.m, self.d)
        with contextlib.redirect_stderr(io.StringIO()) as se, contextlib.redirect_stdout(io.StringIO()):
            rc = rp.main(['verify', '--manifest', self.m, '--dump', self.d, '--plan', out])
        self.assertEqual(rc, rp.EXIT_REFUSED)
        self.assertIn('REFUSED_PARTITION', se.getvalue())
        # the honest plan verifies through the CLI with the flags given again
        rp.write_json(out, legit)
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()) as so:
            rc = rp.main(['verify', '--manifest', self.m, '--dump', self.d, '--plan', out,
                          '--allow-partition', 'nvram_user,fw0_boot', '--i-know-this-is-irreplaceable'])
        self.assertEqual(rc, rp.EXIT_OK)
        self.assertIn('VERIFIED', so.getvalue())

    def test_no_option_abbreviations(self):
        # Review fix: argparse accepted '--i' as --i-know-this-is-irreplaceable.
        for args in (['--allow-partition', 'nvram_user', '--i'], ['--allow', 'nvram_user', '--i-know']):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(SystemExit) as cm:
                    rp.main(['plan', '--manifest', self.m, '--dump', self.d] + args)
                self.assertNotEqual(cm.exception.code, 0)

    def test_opt_in_is_an_allow_list(self):
        self.assertTrue(rp.is_protected('fid99_m0'))
        self.assertTrue(rp.is_protected('something_new'))
        for n in rp.PROTECTED:
            self.assertTrue(rp.is_protected(n))
        for n in rp.OPT_IN | {'fw0_sys', 'fw0_sdfs'}:
            self.assertFalse(rp.is_protected(n))
        # every name of DT's layout falls into exactly one known class
        names = {acpt.canonical_name(r[2], r[3]) for r in acpt.DT_REFERENCE_LAYOUT}
        self.assertEqual(names - rp.PROTECTED - rp.OPT_IN, {'fw0_sys', 'fw0_sdfs'})

    def test_check_plan_entries_rejects_foreign_action(self):
        plan = rp.build_plan(self.m, self.d)
        dump = manifest.load_dump(self.m, self.d)
        table = rp.read_table(dump)
        ent = [dict(plan['entries'][0], action='erase')]
        self.assertCode('PLAN_ACTION', rp.check_plan_entries, ent, table, dump)
        ent = [dict(plan['entries'][0], length=0x2ee200)]
        self.assertCode('PLAN_ACPT', rp.check_plan_entries, ent, table, dump)

    def test_list(self):
        dump = manifest.load_dump(self.m, self.d)
        txt = rp.format_list(dump, rp.read_table(dump))
        self.assertIn('gap_0x00000000_0x00008000', txt)
        self.assertIn('NOT in dump', txt)     # resource partitions beyond 0x480000


class StaticSafetyTests(unittest.TestCase):
    """The tool sources must not be able to talk to hardware or emit command strings."""

    SOURCES = ('acpt.py', 'manifest.py', 'restore_plan.py')
    ALLOWED_IMPORTS = {'__future__', 'argparse', 'json', 'os', 'struct', 'sys', 'zlib', 're', 'hashlib',
                       'datetime', 'pathlib', 'typing', 'dataclasses', 'acpt', 'manifest'}

    def test_imports_stdlib_allowlist(self):
        for src in self.SOURCES:
            tree = ast.parse((HERE / src).read_text())
            for node in ast.walk(tree):
                mods = []
                if isinstance(node, ast.Import):
                    mods = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    mods = [node.module or '']
                for mname in mods:
                    self.assertIn(mname.split('.')[0], self.ALLOWED_IMPORTS, '%s imports %s' % (src, mname))

    def test_no_command_strings(self):
        for src in self.SOURCES:
            text = (HERE / src).read_text()
            for bad in ('AT+', 'WRX', 'clear_history', 'swrite', '/dev/cu', '/dev/tty', 'usb.core',
                        'import serial', 'subprocess', 'socket'):
                self.assertNotIn(bad, text, '%s contains %r' % (src, bad))


if __name__ == '__main__':
    unittest.main(verbosity=2)
