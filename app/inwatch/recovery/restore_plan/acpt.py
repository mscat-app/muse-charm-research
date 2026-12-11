"""ACPT partition-table parsing and validation for the DT Ultra 4 Pro (fw 1.77.1, board A5S27GLY).

Pure data handling: no device access of any kind. The table is parsed from bytes that the caller
already read out of *our own* dump file (or a separate param_raw.bin).

On-disk layout (Actions SDK zephyr/include/partition/partition.h, confirmed on DT's param_raw.bin):

    0x00  'ACPT'            magic
    0x04  u16 version       0x0101 on this unit
    0x06  u16 table_size    0x2E8 on this unit; the u32 CRC sits at table_size-4
    0x08  u16 part_cnt      22 on this unit (MAX_PARTITION_COUNT = 30)
    0x0A  u16 entry_size    24
    0x0C  4 bytes reserved  zero
    0x10  30 x 24-byte entries: name[8], type, file_id, mirror_id:4|storage_id:4, flag,
          u32 offset, u32 size, u32 file_offset
    CRC   zlib.crc32(table[0:table_size-4])

Names are truncated to 8 bytes and are NOT unique on DT's table ('fw0_sdfs' x3, 'nvram_fa' x2), so every
entry gets a canonical name derived from (file_id, mirror_id). All user-facing scope decisions use the
canonical name.
"""
from __future__ import annotations

import re
import struct
import zlib
from dataclasses import dataclass, asdict
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

ACPT_MAGIC = b'ACPT'
ACPT_EMMC_ADDRESS = 0x10000      # fw0_para on DT's eMMC (PLAN 0.1)
ACPT_MIRROR_ADDRESS = 0x18000    # fw1_para
PARAM_PARTITION_SIZE = 0x8000
HEADER_SIZE = 0x10
ENTRY_SIZE = 24
MAX_PARTITION_COUNT = 30
SECTOR = 512

TYPE_NAMES = {0: 'INVALID', 1: 'BOOT', 2: 'SYSTEM', 3: 'RECOVERY', 4: 'DATA', 5: 'TEMP', 6: 'PARAM'}
STORAGE_SD = 1   # STORAGE_ID_SD: SD/eMMC
MIRROR_INVALID = 0xF


class PlanError(Exception):
    """Every refusal / validation failure. `code` is a stable machine-readable tag (tests rely on it)."""

    def __init__(self, code: str, message: str):
        super().__init__('%s: %s' % (code, message))
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------------------------------------
# Canonical names. Key = (file_id, mirror_id or None for "any"); value = (canonical name, raw 8-byte name).
_CANON = {
    (1, 0): ('fw0_boot', 'fw0_boot'),
    (1, 1): ('fw1_boot', 'fw1_boot'),
    (2, 0): ('fw0_para', 'fw0_para'),
    (2, 1): ('fw1_para', 'fw1_para'),
    (3, 0): ('fw0_rec', 'fw0_rec'),
    (4, 0): ('fw0_sys', 'fw0_sys'),
    (5, 0): ('fw0_sdfs', 'fw0_sdfs'),
    (6, None): ('nvram_factory', 'nvram_fa'),
    (7, None): ('nvram_factory_rw', 'nvram_fa'),
    (8, None): ('nvram_user', 'nvram_us'),
    (10, 0): ('sdfs_a', 'fw0_sdfs'),
    (11, 0): ('font', 'font'),
    (12, 0): ('other_res', 'other_re'),
    (13, 0): ('clock_res', 'clock_re'),
    (14, 0): ('power_vi', 'power_vi'),
    (15, 0): ('ring', 'ring_tes'),
    (20, 0): ('sdfs_k', 'fw0_sdfs'),
    (250, 0): ('runtimelog', 'runtimel'),
    (251, 0): ('logbuf', 'logbuf'),
    (252, 0): ('evtbuf', 'evtbuf'),
    (253, 0): ('coredump', 'coredump'),
    (254, 0): ('fw0_temp', 'fw0_temp'),
}


def canonical_name(file_id: int, mirror_id: int) -> str:
    hit = _CANON.get((file_id, mirror_id)) or _CANON.get((file_id, None))
    if hit:
        return hit[0]
    return 'fid%d_m%d' % (file_id, mirror_id)


def expected_raw_name(file_id: int, mirror_id: int) -> Optional[str]:
    hit = _CANON.get((file_id, mirror_id)) or _CANON.get((file_id, None))
    return hit[1] if hit else None


@dataclass(frozen=True)
class Entry:
    index: int
    raw_name: str
    type: int
    file_id: int
    mirror_id: int
    storage_id: int
    flag: int
    offset: int
    size: int
    file_offset: int

    @property
    def name(self) -> str:
        return canonical_name(self.file_id, self.mirror_id)

    @property
    def end(self) -> int:
        return self.offset + self.size

    @property
    def type_name(self) -> str:
        return TYPE_NAMES.get(self.type, str(self.type))

    def key(self) -> Tuple:
        """Everything that defines the entry on disk (index excluded)."""
        return (self.raw_name, self.type, self.file_id, self.mirror_id, self.storage_id, self.flag,
                self.offset, self.size, self.file_offset)

    def to_json(self) -> dict:
        d = asdict(self)
        d['name'] = self.name
        d['type_name'] = self.type_name
        return d


@dataclass(frozen=True)
class Table:
    version: int
    table_size: int
    crc32: int
    entries: Tuple[Entry, ...]
    table_bytes: bytes          # [0:table_size], CRC included

    def by_name(self) -> Dict[str, Entry]:
        return {e.name: e for e in self.entries}


# ---------------------------------------------------------------------------------------------------------
# DT's table as recorded in PLAN 0.1 / nvram/param_decoded.txt (param_raw.bin of fw 1.77.1).
# (raw_name, type, file_id, mirror_id, storage_id, flag, offset, size, file_offset)
DT_REFERENCE_LAYOUT: Tuple[Tuple, ...] = (
    ('fw0_boot', 1, 1, 0, 1, 0, 0x00008000, 0x00008000, 0x00008000),
    ('fw0_para', 6, 2, 0, 1, 0, 0x00010000, 0x00008000, 0x00010000),
    ('fw1_para', 6, 2, 1, 1, 0, 0x00018000, 0x00008000, 0x00018000),
    ('fw1_boot', 1, 1, 1, 1, 0, 0x00020000, 0x00008000, 0x00020000),
    ('fw0_rec', 3, 3, 0, 1, 0, 0x00028000, 0x00078000, 0x00028000),
    ('logbuf', 4, 251, 0, 1, 0, 0x000a0000, 0x00020000, 0x000a0000),
    ('evtbuf', 4, 252, 0, 1, 0, 0x000c0000, 0x00002000, 0x000c0000),
    ('coredump', 4, 253, 0, 1, 0, 0x000c2000, 0x00010000, 0x000c2000),
    ('fw0_sys', 2, 4, 0, 1, 0, 0x000d2000, 0x002ee000, 0x000d2000),
    ('fw0_sdfs', 4, 5, 0, 1, 0, 0x003c0000, 0x00010000, 0x003c0000),
    ('nvram_fa', 4, 6, 0xF, 1, 0, 0x003d0000, 0x00020000, 0x003d0000),
    ('nvram_fa', 4, 7, 0xF, 1, 0, 0x00400000, 0x00040000, 0x00400000),
    ('nvram_us', 4, 8, 0xF, 1, 0, 0x00440000, 0x00040000, 0x00440000),
    ('fw0_sdfs', 4, 10, 0, 1, 0, 0x00480000, 0x00f80000, 0x00480000),
    ('font', 4, 11, 0, 1, 0, 0x01400000, 0x02000000, 0x01400000),
    ('other_re', 4, 12, 0, 1, 0, 0x03400000, 0x02000000, 0x03400000),
    ('clock_re', 4, 13, 0, 1, 0, 0x05400000, 0x06400000, 0x05400000),
    ('power_vi', 4, 14, 0, 1, 0, 0x0b800000, 0x01400000, 0x0b800000),
    ('ring_tes', 4, 15, 0, 1, 0, 0x0cc00000, 0x00300000, 0x0cc00000),
    ('fw0_sdfs', 4, 20, 0, 1, 0, 0x0cf00000, 0x00300000, 0x0cf00000),
    ('fw0_temp', 5, 254, 0, 1, 0, 0x0d200000, 0x00200000, 0x0d200000),
    ('runtimel', 4, 250, 0, 1, 0, 0x0d400000, 0x00100000, 0x0d400000),
)
DT_REFERENCE_VERSION = 0x101
DT_REFERENCE_TABLE_SIZE = 0x2E8
DT_REFERENCE_CRC32 = 0x6250FCAA

# ---------------------------------------------------------------------------------------------------------
# SDK template tables (firmware.xml in the public Actions SDK). Their addresses are NOT DT's; a table that
# carries any of their template-specific placements is refused. Canonical name -> (offset, size).
# Source: zephyr/boards/arm/ats3085s_watch_bootemmc/firmware.xml and
#         application/app_demo/lvgl_demo/boards/ats3085s_dev_watch_ext_nor/firmware.xml
SDK_TEMPLATE_TABLES: Dict[str, Dict[str, Tuple[int, int]]] = {
    'ats3085s_watch_bootemmc': {
        'fw0_boot': (0x0, 0x8000), 'fw1_boot': (0x20000, 0x8000),
        'fw0_para': (0x40000, 0x1000), 'fw1_para': (0x60000, 0x1000),
        'fw0_rec': (0x80000, 0xc0000), 'logbuf': (0x140000, 0x20000),
        'evtbuf': (0x160000, 0x20000), 'coredump': (0x180000, 0x20000),
        'fw0_sys': (0x1a0000, 0x1a0000), 'fw0_sdfs': (0x340000, 0x40000),
        'nvram_factory': (0x380000, 0x20000), 'nvram_factory_rw': (0x3a0000, 0x40000),
        'nvram_user': (0x3e0000, 0x40000),
    },
    'ats3085s_dev_watch_ext_nor': {
        'fw0_boot': (0x0, 0x1000), 'fw0_para': (0x1000, 0x1000), 'fw1_boot': (0x2000, 0x1000),
        'fw1_para': (0x3000, 0x1000), 'fw0_rec': (0x4000, 0x20000), 'fw0_sys': (0x24000, 0x1b7000),
        'fw0_sdfs': (0x1db000, 0x10000), 'nvram_factory': (0x1eb000, 0x1000),
        'nvram_factory_rw': (0x1ec000, 0x2000), 'nvram_user': (0x1ee000, 0x2000),
    },
}


def dt_reference_entries() -> List[Entry]:
    out = []
    for i, r in enumerate(DT_REFERENCE_LAYOUT):
        out.append(Entry(i, *r))
    return out


# ---------------------------------------------------------------------------------------------------------
def looks_like_firmware_xml(head: bytes) -> bool:
    """True for anything that smells like an SDK firmware.xml (or any XML). Never accepted as an input."""
    h = head.lstrip(b'\xef\xbb\xbf \t\r\n')[:4096].lower()
    return h.startswith(b'<?xml') or b'<firmware' in h or b'<partitions' in h or b'<partition>' in h


def parse_firmware_xml_text(text: str) -> Dict[str, Tuple[int, int]]:
    """Extract canonical-name -> (address, size) from an SDK firmware.xml, for template fingerprinting only.

    Regex based on purpose (no XML entity processing). The result is never used as a write address.
    """
    out: Dict[str, Tuple[int, int]] = {}
    for block in re.findall(r'<partition>(.*?)</partition>', text, flags=re.S):
        def tag(t):
            m = re.search(r'<%s>\s*([^<]*?)\s*</%s>' % (t, t), block)
            return m.group(1) if m else None
        addr, size, fid = tag('address'), tag('size'), tag('file_id')
        if addr is None or size is None or fid is None:
            continue
        mir = tag('mirror_id')
        mirror = int(mir, 0) if mir not in (None, '') else MIRROR_INVALID
        out[canonical_name(int(fid, 0), mirror)] = (int(addr, 0), int(size, 0))
    return out


def parse_acpt(buf: bytes, where: str = 'ACPT',
               extra_templates: Optional[Dict[str, Dict[str, Tuple[int, int]]]] = None) -> Table:
    """Parse and structurally validate an ACPT table. Raises PlanError on any defect.

    Order: format, CRC, SDK-template fingerprint (so a template table is named as such), geometry.
    """
    if len(buf) < HEADER_SIZE:
        raise PlanError('ACPT_FORMAT', '%s: buffer too short (%d bytes)' % (where, len(buf)))
    if looks_like_firmware_xml(buf[:4096]):
        raise PlanError('TEMPLATE_TABLE', '%s: input is XML (SDK firmware.xml?); only DT ACPT bytes from our '
                                          'own dump are accepted' % where)
    magic, ver, tsz, cnt, esz = struct.unpack_from('<4sHHHH', buf, 0)
    if magic != ACPT_MAGIC:
        raise PlanError('ACPT_FORMAT', '%s: no ACPT magic (got %r)' % (where, magic))
    if esz != ENTRY_SIZE:
        raise PlanError('ACPT_FORMAT', '%s: entry_size %d != 24' % (where, esz))
    if not 0 < cnt <= MAX_PARTITION_COUNT:
        raise PlanError('ACPT_FORMAT', '%s: part_cnt %d out of 1..%d' % (where, cnt, MAX_PARTITION_COUNT))
    if tsz < HEADER_SIZE + cnt * ENTRY_SIZE + 4 or tsz > PARAM_PARTITION_SIZE or tsz % 4:
        raise PlanError('ACPT_FORMAT', '%s: table_size 0x%x implausible' % (where, tsz))
    if len(buf) < tsz:
        raise PlanError('ACPT_FORMAT', '%s: buffer (%d) shorter than table_size 0x%x' % (where, len(buf), tsz))
    stored = struct.unpack_from('<I', buf, tsz - 4)[0]
    calc = zlib.crc32(buf[:tsz - 4]) & 0xffffffff
    if stored != calc:
        raise PlanError('ACPT_CRC', '%s: CRC stored 0x%08x != zlib.crc32(table[0:0x%x]) 0x%08x'
                        % (where, stored, tsz - 4, calc))
    entries = []
    for i in range(cnt):
        o = HEADER_SIZE + i * ENTRY_SIZE
        raw = buf[o:o + 8]
        name = raw.split(b'\0')[0].decode('latin1')
        t, fid, ms, fl, off, size, foff = struct.unpack_from('<BBBBIII', buf, o + 8)
        entries.append(Entry(i, name, t, fid, ms & 0xF, ms >> 4, fl, off, size, foff))
    # unused slots inside the table area must be empty
    slots_end = min(HEADER_SIZE + MAX_PARTITION_COUNT * ENTRY_SIZE, tsz - 4)
    tail = buf[HEADER_SIZE + cnt * ENTRY_SIZE:slots_end]
    if tail.strip(b'\0'):
        raise PlanError('ACPT_FORMAT', '%s: unused entry slots after part_cnt=%d are not empty' % (where, cnt))
    table = Table(ver, tsz, stored, tuple(entries), bytes(buf[:tsz]))
    reject_template(table.entries, where, extra_templates)
    validate_entries(table.entries, where)
    return table


def validate_entries(entries: Sequence[Entry], where: str = 'ACPT', emmc_size: Optional[int] = None) -> None:
    """Geometry checks: alignment, storage, 32-bit range, optional device size, no overlap, unique names."""
    seen = {}
    for e in entries:
        if e.type == 0 or e.size == 0:
            raise PlanError('ACPT_ENTRY', '%s: entry %d (%s) has invalid type/size' % (where, e.index, e.raw_name))
        if e.storage_id != STORAGE_SD:
            raise PlanError('ACPT_ENTRY', '%s: entry %d (%s) storage_id %d != 1 (SD/eMMC)'
                            % (where, e.index, e.raw_name, e.storage_id))
        if e.offset % SECTOR or e.size % SECTOR:
            raise PlanError('ACPT_ENTRY', '%s: entry %d (%s) not 512-byte aligned (0x%x+0x%x)'
                            % (where, e.index, e.raw_name, e.offset, e.size))
        if e.end > 0xFFFFFFFF:
            raise PlanError('ACPT_RANGE', '%s: entry %d (%s) 0x%x+0x%x wraps the 32-bit address space'
                            % (where, e.index, e.raw_name, e.offset, e.size))
        if emmc_size is not None and e.end > emmc_size:
            raise PlanError('ACPT_RANGE', '%s: entry %d (%s) ends at 0x%x beyond eMMC size 0x%x'
                            % (where, e.index, e.raw_name, e.end, emmc_size))
        exp = expected_raw_name(e.file_id, e.mirror_id)
        if exp is not None and exp != e.raw_name:
            raise PlanError('ACPT_ENTRY', '%s: entry %d file_id %d mirror %d is named %r, expected %r'
                            % (where, e.index, e.file_id, e.mirror_id, e.raw_name, exp))
        if e.name in seen:
            raise PlanError('ACPT_ENTRY', '%s: duplicate partition %s (entries %d and %d)'
                            % (where, e.name, seen[e.name], e.index))
        seen[e.name] = e.index
    ordered = sorted(entries, key=lambda x: x.offset)
    for a, b in zip(ordered, ordered[1:]):
        if b.offset < a.end:
            raise PlanError('ACPT_OVERLAP', '%s: %s [0x%x,0x%x) overlaps %s [0x%x,0x%x)'
                            % (where, a.name, a.offset, a.end, b.name, b.offset, b.end))


def gaps(entries: Iterable[Entry]) -> List[Tuple[str, int, int]]:
    """Unlisted holes between 0 and the end of the last entry: [(name, start, length)]."""
    out, cur = [], 0
    for e in sorted(entries, key=lambda x: x.offset):
        if e.offset > cur:
            out.append(('gap_0x%08x_0x%08x' % (cur, e.offset), cur, e.offset - cur))
        cur = max(cur, e.end)
    return out


def template_matches(entries: Sequence[Entry],
                     extra_templates: Optional[Dict[str, Dict[str, Tuple[int, int]]]] = None
                     ) -> List[str]:
    """Return a description of every placement that comes from an SDK template rather than from DT.

    A placement counts when (canonical name, offset, size) equals a template entry and is NOT also DT's own
    placement (DT and the eMMC template happen to share fw1_boot @0x20000+0x8000).
    """
    dt = {canonical_name(r[2], r[3]): (r[6], r[7]) for r in DT_REFERENCE_LAYOUT}
    templates = dict(SDK_TEMPLATE_TABLES)
    if extra_templates:
        templates.update(extra_templates)
    hits = []
    for tname, tbl in templates.items():
        for e in entries:
            pl = tbl.get(e.name)
            if pl and pl == (e.offset, e.size) and dt.get(e.name) != pl:
                hits.append('%s: %s @0x%x+0x%x' % (tname, e.name, e.offset, e.size))
    return hits


def reject_template(entries: Sequence[Entry], where: str,
                    extra_templates: Optional[Dict[str, Dict[str, Tuple[int, int]]]] = None) -> None:
    hits = template_matches(entries, extra_templates)
    if hits:
        raise PlanError('TEMPLATE_TABLE', '%s carries SDK template firmware.xml placements, not DT\'s: %s'
                        % (where, '; '.join(hits)))


def compare_to_reference(table: Table) -> List[str]:
    """Differences between `table` and DT's recorded fw 1.77.1 layout (empty list = identical)."""
    diffs = []
    if table.version != DT_REFERENCE_VERSION:
        diffs.append('version 0x%x != 0x%x' % (table.version, DT_REFERENCE_VERSION))
    if table.table_size != DT_REFERENCE_TABLE_SIZE:
        diffs.append('table_size 0x%x != 0x%x' % (table.table_size, DT_REFERENCE_TABLE_SIZE))
    ref = dt_reference_entries()
    if len(table.entries) != len(ref):
        diffs.append('part_cnt %d != %d' % (len(table.entries), len(ref)))
    for a, b in zip(table.entries, ref):
        if a.key() != b.key():
            diffs.append('entry %d: %r != reference %r' % (a.index, a.key(), b.key()))
    if not diffs and table.crc32 != DT_REFERENCE_CRC32:
        diffs.append('crc 0x%08x != 0x%08x' % (table.crc32, DT_REFERENCE_CRC32))
    return diffs


def build_acpt(entries: Sequence[Tuple], version: int = 0x101, table_size: int = 0x2E8,
               fix_crc: bool = True) -> bytes:
    """Serialise entries (same tuple layout as DT_REFERENCE_LAYOUT) into ACPT bytes. Used by the tests to
    synthesise tables; it never touches a device."""
    buf = bytearray(table_size)
    struct.pack_into('<4sHHHH', buf, 0, ACPT_MAGIC, version, table_size, len(entries), ENTRY_SIZE)
    for i, (name, t, fid, mir, st, fl, off, size, foff) in enumerate(entries):
        o = HEADER_SIZE + i * ENTRY_SIZE
        nb = name.encode('latin1')[:8]
        buf[o:o + len(nb)] = nb
        struct.pack_into('<BBBBIII', buf, o + 8, t, fid, (st << 4) | (mir & 0xF), fl, off, size, foff)
    if fix_crc:
        struct.pack_into('<I', buf, table_size - 4, zlib.crc32(bytes(buf[:table_size - 4])) & 0xffffffff)
    return bytes(buf)
