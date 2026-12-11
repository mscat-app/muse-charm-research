#!/usr/bin/env python3
"""Restore planner (write side), DRY-RUN ONLY.

PLAN section 1 item 5. Builds a list of eMMC ranges that a *future, separately approved* write tool may
restore, using:
  * addresses only from DT's own ACPT partition table, parsed out of our own dump at eMMC 0x10000 (CRC must
    verify, must equal DT's recorded fw 1.77.1 layout, optionally cross-checked against param_raw.bin);
  * bytes only from our own dump file, verified against its manifest (sha256 + per-block crc32).

This module contains no USB, serial or network code and cannot send anything. Its only outputs are a text
table on stdout and, on request, a JSON plan file.

Scope:
  default             fw0_sys
  --with-sdfs         + fw0_sdfs (file_id 5)
  --allow-partition=X any other ACPT partition (e.g. logbuf). Irreplaceable regions (nvram_factory,
                      nvram_factory_rw, nvram_user, fw0_boot, fw1_boot, fw0_para, fw1_para, fw0_rec and
                      unlisted gaps, and any name not on the OPT_IN allow-list) additionally need
                      --i-know-this-is-irreplaceable. `verify` needs the same flags again for them.

Subcommands: plan, verify (re-derive a saved plan from dump+manifest and compare), list.
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import sys
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parent))

from acpt import (ACPT_EMMC_ADDRESS, ACPT_MIRROR_ADDRESS, PARAM_PARTITION_SIZE, SECTOR, PlanError, Table,  # noqa: E402
                  compare_to_reference, gaps, parse_acpt, parse_firmware_xml_text, validate_entries)
from manifest import Dump, forbidden_location, load_dump, read_input_file, sha256_hex  # noqa: E402

PLAN_FORMAT = 'muse-restore-plan'
PLAN_FORMAT_VERSION = 1
ACTION = 'restore_range_from_dump'          # the only action a plan may contain
ALLOWED_ACTIONS = frozenset([ACTION])

DEFAULT_SCOPE = ('fw0_sys',)
SDFS = 'fw0_sdfs'
PROTECTED = frozenset(['nvram_factory', 'nvram_factory_rw', 'nvram_user', 'fw0_boot', 'fw1_boot',
                       'fw0_para', 'fw1_para', 'fw0_rec'])
# Partitions that --allow-partition may add WITHOUT the irreplaceable acknowledgement. This is an allow-list:
# every name not listed here (and not in the default scope / --with-sdfs) is treated as irreplaceable, so a
# new or unexpected name can never slip into the cheap opt-in class.
OPT_IN = frozenset(['logbuf', 'evtbuf', 'coredump', 'sdfs_a', 'font', 'other_res', 'clock_res', 'power_vi',
                    'ring', 'sdfs_k', 'fw0_temp', 'runtimelog'])
assert not (PROTECTED & OPT_IN)
EXIT_OK, EXIT_REFUSED = 0, 2


# ---------------------------------------------------------------------------------------------------------
def is_protected(name: str) -> bool:
    if name in PROTECTED or name.startswith('gap_'):
        return True
    return not (name in DEFAULT_SCOPE or name == SDFS or name in OPT_IN)


def classify(name: str) -> str:
    if name in DEFAULT_SCOPE:
        return 'default'
    if name == SDFS:
        return '--with-sdfs'
    if is_protected(name):
        return 'irreplaceable (--allow-partition + --i-know-this-is-irreplaceable)'
    return 'opt-in (--allow-partition)'


def acth_check(region: bytes) -> dict:
    """Check the ACTHHTCA app header inside a partition region. Returns a dict with 'ok' and details."""
    r = dict(ok=False, magic=False)
    if region[:8] != b'ACTHHTCA':
        r['reason'] = 'no ACTHHTCA magic'
        return r
    r['magic'] = True
    img_size, img_ck, hdr_ck = struct.unpack_from('<III', region, 0x18)
    hdr_size = struct.unpack_from('<H', region, 0x24)[0]
    r.update(data_size=img_size, header_size=hdr_size, data_sum='%08x' % img_ck, header_sum='%08x' % hdr_ck)
    if hdr_size < 0x28 or hdr_size % 4 or img_size == 0 or img_size % 4 or hdr_size + img_size > len(region):
        r['reason'] = 'header_size/data_size implausible (data_size 0 means mbrec skips the data check)'
        return r

    def nsum32(b: bytes) -> int:
        return (~sum(struct.unpack('<%dI' % (len(b) // 4), b))) & 0xffffffff

    h = bytearray(region[:hdr_size])
    struct.pack_into('<I', h, 0x20, 0)
    r['header_sum_ok'] = nsum32(bytes(h)) == hdr_ck
    r['data_sum_ok'] = nsum32(region[hdr_size:hdr_size + img_size]) == img_ck
    r['ok'] = r['header_sum_ok'] and r['data_sum_ok']
    if not r['ok']:
        r['reason'] = 'checksum mismatch'
    return r


def tail_state(b: bytes) -> str:
    if not b:
        return 'none'
    if b.count(0xFF) == len(b):
        return 'all 0xFF'
    if b.count(0) == len(b):
        return 'all 0x00'
    return 'other data'


def expect_check(dump: Dump, table: Table, part: str, path: str) -> dict:
    """Inverse check: the dump's `part` region must start with exactly the bytes of `path`."""
    ent = table.by_name().get(part)
    if ent is None:
        raise PlanError('EXPECT_MISMATCH', 'partition %s not in ACPT' % part)
    ap, want = read_input_file(path, 'expected %s image' % part)
    if len(want) == 0 or len(want) > ent.size:
        raise PlanError('EXPECT_MISMATCH', '%s: %s is %d bytes, partition is 0x%x' % (part, ap, len(want), ent.size))
    region, _ = dump.read(ent.offset, ent.size)
    if region[:len(want)] != want:
        first = next(i for i in range(len(want)) if region[i] != want[i])
        raise PlanError('EXPECT_MISMATCH', '%s region in dump differs from %s at partition offset 0x%x '
                                           '(eMMC 0x%x)' % (part, ap, first, ent.offset + first))
    return dict(partition=part, file=ap, sha256=sha256_hex(want), length=len(want), equal=True,
                tail_after_file=tail_state(region[len(want):]))


def load_templates(paths: Sequence[str]) -> Dict[str, Dict]:
    out = {}
    for p in paths or ():
        ap, raw = read_input_file(p, 'template xml')
        tbl = parse_firmware_xml_text(raw.decode('utf-8', 'replace'))
        if not tbl:
            raise PlanError('TEMPLATE_XML', '%s: no <partition> entries found' % ap)
        out['file:' + os.path.basename(ap)] = tbl
    return out


def read_table(dump: Dump, emmc_size: Optional[int] = None,
               extra_templates: Optional[Dict] = None) -> Table:
    region, _ = dump.read(ACPT_EMMC_ADDRESS, PARAM_PARTITION_SIZE)
    table = parse_acpt(region, 'dump ACPT @0x%x' % ACPT_EMMC_ADDRESS, extra_templates)
    validate_entries(table.entries, 'dump ACPT', emmc_size)
    diffs = compare_to_reference(table)
    if diffs:
        raise PlanError('LAYOUT_MISMATCH', 'dump ACPT differs from DT fw 1.77.1 layout (update '
                                           'DT_REFERENCE_LAYOUT only after review): ' + '; '.join(diffs))
    return table


def mirror_status(dump: Dump, table: Table) -> str:
    if not dump.covers(ACPT_MIRROR_ADDRESS, PARAM_PARTITION_SIZE):
        return 'not in dump'
    region, _ = dump.read(ACPT_MIRROR_ADDRESS, PARAM_PARTITION_SIZE)
    try:
        t2 = parse_acpt(region, 'dump fw1_para @0x%x' % ACPT_MIRROR_ADDRESS)
    except PlanError as ex:
        return 'no valid ACPT (%s)' % ex.code
    if t2.table_bytes == table.table_bytes:
        return 'identical'
    if [e.key() for e in t2.entries] != [e.key() for e in table.entries]:
        raise PlanError('PARA_MISMATCH', 'fw1_para holds a valid ACPT whose entries differ from fw0_para')
    return 'same entries, different header bytes'


def param_cross_check(table: Table, path: str, extra_templates: Optional[Dict] = None) -> dict:
    ap, raw = read_input_file(path, 'param')
    other = parse_acpt(raw, 'param file %s' % ap, extra_templates)
    if other.table_bytes != table.table_bytes:
        raise PlanError('PARAM_MISMATCH', 'ACPT in %s differs from the dump ACPT' % ap)
    return dict(file=ap, sha256=sha256_hex(raw), acpt_identical=True)


def resolve_scope(table: Table, with_sdfs: bool, allow: Sequence[str], ack: bool) -> List[str]:
    known = set(table.by_name()) | {g[0] for g in gaps(table.entries)}
    names = list(DEFAULT_SCOPE)
    if with_sdfs:
        names.append(SDFS)
    for raw in allow or ():
        for n in (x.strip() for x in raw.split(',')):
            if not n:
                continue
            if n not in known:
                raise PlanError('UNKNOWN_PARTITION', '%r is not an ACPT partition or gap; known: %s'
                                % (n, ', '.join(sorted(known))))
            if is_protected(n) and not ack:
                raise PlanError('REFUSED_PARTITION', '%s is irreplaceable; it needs --allow-partition=%s '
                                                     'together with --i-know-this-is-irreplaceable' % (n, n))
            if n not in names:
                names.append(n)
    return names


def span_of(table: Table, name: str):
    e = table.by_name().get(name)
    if e is not None:
        return dict(partition=name, acpt_index=e.index, acpt_name=e.raw_name, file_id=e.file_id,
                    type=e.type_name, emmc_address=e.offset, length=e.size)
    for g, start, length in gaps(table.entries):
        if g == name:
            return dict(partition=name, acpt_index=None, acpt_name=None, file_id=None, type='GAP',
                        emmc_address=start, length=length)
    raise PlanError('UNKNOWN_PARTITION', name)


def check_plan_entries(entries: Sequence[dict], table: Table, dump: Dump) -> None:
    """Independent re-check: every entry equals its ACPT entry/gap exactly and its bytes match the dump."""
    seen = set()
    for it in entries:
        if it.get('action') not in ALLOWED_ACTIONS:
            raise PlanError('PLAN_ACTION', 'action %r not allowed' % it.get('action'))
        ref = span_of(table, it['partition'])
        if (it['emmc_address'], it['length']) != (ref['emmc_address'], ref['length']):
            raise PlanError('PLAN_ACPT', '%s address/length differ from the ACPT' % it['partition'])
        if is_protected(it['partition']) != it['irreplaceable']:
            raise PlanError('PLAN_ACPT', '%s irreplaceable flag wrong' % it['partition'])
        if it['source_file'] != dump.path:
            raise PlanError('PLAN_SOURCE', '%s source is not our dump' % it['partition'])
        data, off = dump.read(it['emmc_address'], it['length'])
        if off != it['source_offset'] or sha256_hex(data) != it['sha256']:
            raise PlanError('PLAN_SOURCE', '%s source offset/sha256 differ from the dump' % it['partition'])
        if it['emmc_address'] % SECTOR or it['length'] % SECTOR:
            raise PlanError('PLAN_ACPT', '%s not sector aligned' % it['partition'])
        if it['partition'] in seen:
            raise PlanError('PLAN_ACPT', 'duplicate %s' % it['partition'])
        seen.add(it['partition'])
    s = sorted(entries, key=lambda x: x['emmc_address'])
    for a, b in zip(s, s[1:]):
        if b['emmc_address'] < a['emmc_address'] + a['length']:
            raise PlanError('PLAN_ACPT', '%s overlaps %s' % (a['partition'], b['partition']))


def plan_digest(plan: dict) -> str:
    body = {k: v for k, v in plan.items() if k != 'plan_sha256'}
    return sha256_hex(json.dumps(body, sort_keys=True, separators=(',', ':')).encode())


def build_plan(manifest_path: str, dump_path: Optional[str] = None, with_sdfs: bool = False,
               allow: Sequence[str] = (), ack: bool = False, param_path: Optional[str] = None,
               expect_app: Optional[str] = None, expect_sdfs: Optional[str] = None,
               template_xml: Sequence[str] = (), emmc_size: Optional[int] = None) -> dict:
    extra = load_templates(template_xml)
    dump = load_dump(manifest_path, dump_path)
    table = read_table(dump, emmc_size, extra)
    mstat = mirror_status(dump, table)
    pchk = param_cross_check(table, param_path, extra) if param_path else None
    names = resolve_scope(table, with_sdfs, allow, ack)

    entries = []
    for n in names:
        sp = span_of(table, n)
        data, off = dump.read(sp['emmc_address'], sp['length'])
        sp.update(action=ACTION, end=sp['emmc_address'] + sp['length'], lba=sp['emmc_address'] // SECTOR,
                  sectors=sp['length'] // SECTOR, sha256=sha256_hex(data),
                  crc32='%08x' % (zlib.crc32(data) & 0xffffffff), source_file=dump.path, source_offset=off,
                  irreplaceable=is_protected(n))
        entries.append(sp)
    entries.sort(key=lambda x: x['emmc_address'])

    checks = {}
    sys_ent = table.by_name()['fw0_sys']
    if any(e['partition'] == 'fw0_sys' for e in entries):
        region, _ = dump.read(sys_ent.offset, sys_ent.size)
        ac = acth_check(region)
        checks['fw0_sys_acth'] = ac
        if not ac['ok']:
            raise PlanError('ACTH_INVALID', 'fw0_sys in the dump has no valid ACTH image: %s' % ac.get('reason'))
    exp = []
    if expect_app:
        exp.append(expect_check(dump, table, 'fw0_sys', expect_app))
    if expect_sdfs:
        exp.append(expect_check(dump, table, SDFS, expect_sdfs))
    checks['expect'] = exp

    check_plan_entries(entries, table, dump)
    plan = dict(
        plan_format=PLAN_FORMAT, plan_format_version=PLAN_FORMAT_VERSION, dry_run=True,
        generated_utc=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        note='Dry-run plan. Nothing was sent to any device. A separately approved write tool must re-verify '
             'this plan against the dump (restore_plan.py verify) before using it.',
        dump=dict(file=dump.path, size=len(dump.data), sha256=dump.sha256, manifest=dump.manifest_path,
                  manifest_sha256=dump.manifest_sha256,
                  ranges=[dict(emmc_address=r.emmc_address, length=r.length, file_offset=r.file_offset)
                          for r in dump.ranges]),
        acpt=dict(emmc_address=ACPT_EMMC_ADDRESS, version=table.version, table_size=table.table_size,
                  crc32='%08x' % table.crc32, part_cnt=len(table.entries), table_sha256=sha256_hex(table.table_bytes),
                  matches_dt_reference=True, fw1_para=mstat, param_cross_check=pchk,
                  gaps=[dict(name=g, emmc_address=s, length=l) for g, s, l in gaps(table.entries)]),
        scope=dict(with_sdfs=SDFS in names, allow=[n for n in names if n not in DEFAULT_SCOPE and n != SDFS],
                   irreplaceable_ack=bool(ack)),
        entries=entries,
        checks=checks,
    )
    plan['plan_sha256'] = plan_digest(plan)
    return plan


def verify_plan(plan_path: str, manifest_path: str, dump_path: Optional[str] = None,
                allow: Sequence[str] = (), ack: bool = False) -> dict:
    """Re-derive a saved plan and compare.

    The plan file's own scope is never enough to put an irreplaceable region into a verified plan: every
    irreplaceable partition it contains must be named again by the caller (`allow`, i.e. --allow-partition)
    together with `ack` (--i-know-this-is-irreplaceable). Otherwise a hand-made plan with a recomputed digest
    could carry nvram/boot/param/rec ranges through verification.
    """
    ap, raw = read_input_file(plan_path, 'plan')
    try:
        plan = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as ex:
        raise PlanError('PLAN_FORMAT', 'plan %s is not JSON: %s' % (ap, ex))
    if plan.get('plan_format') != PLAN_FORMAT or plan.get('plan_format_version') != PLAN_FORMAT_VERSION \
            or plan.get('dry_run') is not True:
        raise PlanError('PLAN_FORMAT', 'not a %s v%d dry-run plan' % (PLAN_FORMAT, PLAN_FORMAT_VERSION))
    if plan.get('plan_sha256') != plan_digest(plan):
        raise PlanError('PLAN_DIGEST', 'plan_sha256 does not match the plan contents (edited?)')
    sc = plan.get('scope')
    if not isinstance(sc, dict) or not isinstance(sc.get('allow', []), list) \
            or not all(isinstance(n, str) for n in sc.get('allow', [])) \
            or not isinstance(plan.get('entries'), list):
        raise PlanError('PLAN_FORMAT', 'plan scope/entries malformed')
    named = {x.strip() for raw in (allow or ()) for x in raw.split(',') if x.strip()}
    claimed = set(sc.get('allow', [])) | {e.get('partition') for e in plan['entries'] if isinstance(e, dict)}
    for n in sorted(x for x in claimed if isinstance(x, str) and is_protected(x)):
        if not ack or n not in named:
            raise PlanError('REFUSED_PARTITION', 'plan contains irreplaceable %s; verify needs '
                                                 '--allow-partition=%s and --i-know-this-is-irreplaceable '
                                                 'again (the plan file alone is not enough)' % (n, n))
    fresh = build_plan(manifest_path, dump_path, with_sdfs=sc.get('with_sdfs', False) is True,
                       allow=list(sc.get('allow', [])), ack=bool(ack and sc.get('irreplaceable_ack') is True))
    for k in ('sha256', 'size'):
        if fresh['dump'][k] != plan['dump'][k]:
            raise PlanError('PLAN_STALE', 'dump %s differs from the plan' % k)
    for k in ('crc32', 'table_sha256', 'part_cnt'):
        if fresh['acpt'][k] != plan['acpt'][k]:
            raise PlanError('PLAN_STALE', 'ACPT %s differs from the plan' % k)
    strip = lambda es: [{k: v for k, v in e.items() if k != 'source_file'} for e in es]
    if strip(fresh['entries']) != strip(plan['entries']):
        raise PlanError('PLAN_STALE', 'plan entries differ from a fresh derivation')
    return fresh


# ---------------------------------------------------------------------------------------------------------
def format_table(plan: dict) -> str:
    cols = ('partition', 'acpt#', 'fid', 'eMMC addr', 'length', 'end', 'LBA', 'sha256 (dump bytes)',
            'source offset')
    rows = []
    for e in plan['entries']:
        rows.append((e['partition'] + (' [IRREPLACEABLE]' if e['irreplaceable'] else ''),
                     '-' if e['acpt_index'] is None else str(e['acpt_index']),
                     '-' if e['file_id'] is None else str(e['file_id']),
                     '0x%08x' % e['emmc_address'], '0x%08x' % e['length'], '0x%08x' % e['end'],
                     str(e['lba']), e['sha256'], '0x%08x' % e['source_offset']))
    w = [max(len(c), *(len(r[i]) for r in rows)) if rows else len(c) for i, c in enumerate(cols)]
    line = lambda r: '  '.join(s.ljust(w[i]) for i, s in enumerate(r))
    a = plan['acpt']
    out = ['DRY-RUN restore plan (nothing is sent; no device is opened)',
           'dump      %s  sha256 %s' % (plan['dump']['file'], plan['dump']['sha256']),
           'manifest  %s' % plan['dump']['manifest'],
           'ACPT      @0x%x v0x%x size 0x%x entries %d crc32 %s (verified, equals DT fw 1.77.1 layout); '
           'fw1_para: %s' % (a['emmc_address'], a['version'], a['table_size'], a['part_cnt'], a['crc32'],
                             a['fw1_para']),
           'param     %s' % ('identical ACPT in ' + a['param_cross_check']['file'] if a['param_cross_check']
                             else 'not cross-checked (no --param)'),
           '', line(cols), line(['-' * x for x in w])]
    out += [line(r) for r in rows]
    out.append('')
    out.append('source file for every row: %s' % plan['dump']['file'])
    ac = plan['checks'].get('fw0_sys_acth')
    if ac:
        out.append('fw0_sys ACTH: header sum ok, data sum ok, data_size 0x%x' % ac['data_size'])
    for x in plan['checks'].get('expect', []):
        out.append('expect %s: dump region == %s (%d bytes, sha256 %s); rest of partition: %s'
                   % (x['partition'], x['file'], x['length'], x['sha256'], x['tail_after_file']))
    out.append('plan_sha256 %s' % plan['plan_sha256'])
    return '\n'.join(out)


def format_list(dump: Dump, table: Table) -> str:
    rows = []
    items = [(e.offset, e.name, e.raw_name, str(e.file_id), e.size) for e in table.entries]
    items += [(s, g, '-', '-', l) for g, s, l in gaps(table.entries)]
    for off, name, raw, fid, size in sorted(items):
        rows.append('%-28s %-9s %-4s 0x%08x 0x%08x  %-10s %s' % (
            name, raw, fid, off, size, 'in dump' if dump.covers(off, size) else 'NOT in dump', classify(name)))
    return '\n'.join(['%-28s %-9s %-4s %-10s %-10s  %-10s %s' % ('partition', 'acpt name', 'fid', 'address',
                                                               'length', 'coverage', 'scope class')] + rows)


def safe_output_path(path: str, forbidden: Sequence[str]) -> str:
    ap = os.path.abspath(path)
    if forbidden_location(ap):
        raise PlanError('OUTPUT_PATH', 'refusing to write under /dev or /Volumes: %s' % ap)
    if any(f and os.path.abspath(f) == ap for f in forbidden):
        raise PlanError('OUTPUT_PATH', 'refusing to overwrite an input file: %s' % ap)
    if os.path.exists(ap) and not os.path.isfile(ap):
        raise PlanError('OUTPUT_PATH', 'output exists and is not a regular file: %s' % ap)
    return ap


def write_json(path: str, obj: dict) -> None:
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, indent=2, sort_keys=True)
        f.write('\n')
    os.replace(tmp, path)


def main(argv: Optional[Sequence[str]] = None) -> int:
    # allow_abbrev=False everywhere: '--i' must not silently mean --i-know-this-is-irreplaceable.
    ap = argparse.ArgumentParser(description='Dry-run restore planner (no device access).', allow_abbrev=False)
    sub = ap.add_subparsers(dest='cmd')
    sub.required = True

    def common(p):
        p.add_argument('--manifest', required=True, help='manifest JSON of our own dump')
        p.add_argument('--dump', help='dump image (default: image_file next to the manifest)')

    p = sub.add_parser('plan', help='build a dry-run plan', allow_abbrev=False)
    common(p)
    p.add_argument('--param', help='param_raw.bin to cross-check the dump ACPT against')
    p.add_argument('--with-sdfs', action='store_true', help='also plan fw0_sdfs (file_id 5)')
    p.add_argument('--allow-partition', action='append', default=[], metavar='NAME',
                   help='add a partition (or gap_...) to the plan; repeatable or comma separated')
    p.add_argument('--i-know-this-is-irreplaceable', dest='ack', action='store_true',
                   help='required in addition to --allow-partition for nvram/boot/param/rec/gaps')
    p.add_argument('--expect-app', help='stock app.bin that the dump fw0_sys region must start with')
    p.add_argument('--expect-sdfs', help='sdfs.bin that the dump fw0_sdfs region must start with')
    p.add_argument('--template-xml', action='append', default=[],
                   help='extra SDK firmware.xml to fingerprint and reject (never used for addresses)')
    p.add_argument('--emmc-size', type=lambda s: int(s, 0), help='refuse ACPT entries beyond this size')
    p.add_argument('--json', help='write the plan JSON here')

    v = sub.add_parser('verify', help='re-derive a saved plan from dump+manifest and compare', allow_abbrev=False)
    common(v)
    v.add_argument('--plan', required=True)
    v.add_argument('--allow-partition', action='append', default=[], metavar='NAME',
                   help='must name again every irreplaceable partition the plan contains')
    v.add_argument('--i-know-this-is-irreplaceable', dest='ack', action='store_true',
                   help='required again if the plan contains nvram/boot/param/rec/gap ranges')

    ls = sub.add_parser('list', help='list ACPT partitions, gaps, dump coverage and scope class',
                        allow_abbrev=False)
    common(ls)

    a = ap.parse_args(argv)
    try:
        if a.cmd == 'plan':
            out = safe_output_path(a.json, [a.dump, a.manifest, a.param, a.expect_app, a.expect_sdfs]) \
                if a.json else None
            plan = build_plan(a.manifest, a.dump, a.with_sdfs, a.allow_partition, a.ack, a.param,
                              a.expect_app, a.expect_sdfs, a.template_xml, a.emmc_size)
            print(format_table(plan))
            if out:
                write_json(out, plan)
                print('plan JSON written to %s' % out)
        elif a.cmd == 'verify':
            fresh = verify_plan(a.plan, a.manifest, a.dump, a.allow_partition, a.ack)
            print('VERIFIED: %s matches a fresh derivation (%d entries)' % (a.plan, len(fresh['entries'])))
        else:
            dump = load_dump(a.manifest, a.dump)
            print(format_list(dump, read_table(dump)))
    except PlanError as ex:
        print('REFUSED %s: %s' % (ex.code, ex.message), file=sys.stderr)
        return EXIT_REFUSED
    return EXIT_OK


if __name__ == '__main__':
    sys.exit(main())
