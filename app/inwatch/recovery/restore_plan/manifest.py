"""Dump manifest: format definition, writer (for tests and for the read-only dumper to adopt) and validator.

Format "muse-emmc-dump-manifest", version 1 (JSON, UTF-8):

    {
      "format": "muse-emmc-dump-manifest",
      "format_version": 1,
      "image_file": "emmc_0x0_0x480000.bin",   # basename, resolved next to the manifest unless --dump given
      "image_size": 4718592,                    # bytes
      "image_sha256": "<64 hex>",               # of the whole image file
      "block_size": 16384,                      # bytes, multiple of 512; granularity of block_crc32
      "ranges": [
        {
          "emmc_address": 0,                    # eMMC user-area byte address of the first byte
          "length": 4718592,                    # bytes, multiple of 512
          "file_offset": 0,                     # where those bytes start inside image_file
          "read_passes": 2,                     # how many times every block was read (>= 2 required)
          "passes_identical": true,             # all passes byte-identical (required)
          "block_crc32": ["1a2b3c4d", ...]      # zlib.crc32 of each block_size chunk of this range,
                                                # 8 lowercase hex digits, last chunk may be short
        }
      ],
      "source": { ... }                         # free-form provenance (tool, storage, is_sub, board, fw,
                                                # created_utc); informational, never trusted for addresses
    }

Unknown extra keys are ignored (forward compatible). Ranges must not overlap, neither in the image file nor
in eMMC address space.
"""
from __future__ import annotations

import hashlib
import json
import os
import zlib
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from acpt import PlanError, SECTOR, looks_like_firmware_xml

FORMAT = 'muse-emmc-dump-manifest'
FORMAT_VERSION = 1
DEFAULT_BLOCK_SIZE = 0x4000
MIN_READ_PASSES = 2


@dataclass(frozen=True)
class Range:
    emmc_address: int
    length: int
    file_offset: int

    @property
    def emmc_end(self) -> int:
        return self.emmc_address + self.length


@dataclass(frozen=True)
class Dump:
    path: str                 # absolute path of the image file
    data: bytes               # whole image (read once, kept in memory; 4.5 MB for the planned dump)
    sha256: str
    manifest_path: str
    manifest_sha256: str
    ranges: Tuple[Range, ...]
    unwitnessed: Tuple[int, ...] = ()   # eMMC byte addresses of 512-byte sectors the dumper could not witness

    def locate(self, address: int, length: int) -> Tuple[Range, int]:
        """Return (range, file_offset) for an eMMC span that must lie entirely inside one range."""
        for r in self.ranges:
            if r.emmc_address <= address and address + length <= r.emmc_end:
                return r, r.file_offset + (address - r.emmc_address)
        raise PlanError('NOT_COVERED', 'eMMC span 0x%x+0x%x is not fully covered by one range of the dump'
                        % (address, length))

    def read(self, address: int, length: int) -> Tuple[bytes, int]:
        _, off = self.locate(address, length)
        bad = [a for a in self.unwitnessed if a + SECTOR > address and a < address + length]
        if bad:
            raise PlanError('UNWITNESSED', 'eMMC span 0x%x+0x%x contains %d sector(s) the dumper could not witness '
                            '(first 0x%x); such bytes are never used' % (address, length, len(bad), bad[0]))
        return self.data[off:off + length], off

    def covers(self, address: int, length: int) -> bool:
        try:
            self.locate(address, length)
            return True
        except PlanError:
            return False


def sha256_hex(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def block_crcs(chunk: bytes, block_size: int) -> List[str]:
    return ['%08x' % (zlib.crc32(chunk[i:i + block_size]) & 0xffffffff) for i in range(0, len(chunk), block_size)]


def make_manifest(image: bytes, image_file: str, ranges: Sequence[Tuple[int, int, int]],
                  block_size: int = DEFAULT_BLOCK_SIZE, read_passes: int = 2, source: Optional[dict] = None
                  ) -> dict:
    """Build a manifest dict for `image`. ranges = [(emmc_address, length, file_offset)]."""
    rs = []
    for addr, length, foff in ranges:
        rs.append(dict(emmc_address=addr, length=length, file_offset=foff, read_passes=read_passes,
                       passes_identical=True, block_crc32=block_crcs(image[foff:foff + length], block_size)))
    return dict(format=FORMAT, format_version=FORMAT_VERSION, image_file=os.path.basename(image_file),
                image_size=len(image), image_sha256=sha256_hex(image), block_size=block_size, ranges=rs,
                source=source or {})


_FORBIDDEN_ROOTS = ('/dev', '/volumes')


def forbidden_location(path: str) -> bool:
    """True if `path` is, or resolves (symlinks followed) to, something under /dev or /Volumes.

    Compared case-insensitively: the default macOS file system is case-insensitive, so '/volumes/x'
    and '/DEV/disk2' name the same places.
    """
    for cand in (os.path.abspath(path), os.path.realpath(path)):
        low = cand.casefold()
        if any(low == r or low.startswith(r + '/') for r in _FORBIDDEN_ROOTS):
            return True
    return False


def _regular_file(path: str, what: str) -> str:
    """Refuse anything that is not a plain local file: no device nodes, nothing under /dev or /Volumes."""
    ap = os.path.abspath(path)
    if forbidden_location(ap):
        raise PlanError('INPUT_PATH', '%s %s: device nodes and mounted volumes are never read' % (what, ap))
    if not os.path.isfile(ap):
        raise PlanError('INPUT_PATH', '%s %s: not a regular file' % (what, ap))
    return ap


def read_input_file(path: str, what: str) -> Tuple[str, bytes]:
    ap = _regular_file(path, what)
    with open(ap, 'rb') as f:
        return ap, f.read()


def _int(d: dict, k: str, where: str) -> int:
    v = d.get(k)
    if not isinstance(v, int) or isinstance(v, bool) or v < 0:
        raise PlanError('MANIFEST_FORMAT', '%s: %r must be a non-negative integer' % (where, k))
    return v


def load_dump(manifest_path: str, dump_path: Optional[str] = None) -> Dump:
    """Load + fully verify manifest and image. Raises PlanError on the first defect."""
    mpath, mraw = read_input_file(manifest_path, 'manifest')
    if looks_like_firmware_xml(mraw[:4096]):
        raise PlanError('TEMPLATE_TABLE', 'manifest %s is XML (SDK firmware.xml?), refused' % mpath)
    try:
        m = json.loads(mraw.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as ex:
        raise PlanError('MANIFEST_FORMAT', 'manifest %s is not valid JSON: %s' % (mpath, ex))
    if not isinstance(m, dict) or m.get('format') != FORMAT or m.get('format_version') != FORMAT_VERSION:
        raise PlanError('MANIFEST_FORMAT', 'manifest %s: format must be %s v%d' % (mpath, FORMAT, FORMAT_VERSION))
    image_file = m.get('image_file')
    if not isinstance(image_file, str) or not image_file:
        raise PlanError('MANIFEST_FORMAT', 'manifest: image_file missing')
    if dump_path is None:
        dump_path = os.path.join(os.path.dirname(mpath), os.path.basename(image_file))
    dpath = _regular_file(dump_path, 'dump')
    with open(dpath, 'rb') as f:
        head = f.read(4096)
    if looks_like_firmware_xml(head):
        raise PlanError('TEMPLATE_TABLE', 'dump %s is XML (SDK firmware.xml?), refused' % dpath)
    with open(dpath, 'rb') as f:
        data = f.read()
    size = _int(m, 'image_size', 'manifest')
    if size != len(data):
        raise PlanError('MANIFEST_SIZE', 'image_size %d != dump file length %d' % (size, len(data)))
    want = m.get('image_sha256')
    got = sha256_hex(data)
    if not isinstance(want, str) or want.lower() != got:
        raise PlanError('MANIFEST_SHA', 'image_sha256 %s != sha256(dump) %s' % (want, got))
    bs = _int(m, 'block_size', 'manifest')
    if bs == 0 or bs % SECTOR:
        raise PlanError('MANIFEST_FORMAT', 'block_size %d must be a positive multiple of 512' % bs)
    raw_ranges = m.get('ranges')
    if not isinstance(raw_ranges, list) or not raw_ranges:
        raise PlanError('MANIFEST_FORMAT', 'ranges must be a non-empty list')
    ranges = []
    for i, r in enumerate(raw_ranges):
        where = 'ranges[%d]' % i
        if not isinstance(r, dict):
            raise PlanError('MANIFEST_FORMAT', '%s is not an object' % where)
        rg = Range(_int(r, 'emmc_address', where), _int(r, 'length', where), _int(r, 'file_offset', where))
        if rg.length == 0 or rg.length % SECTOR or rg.emmc_address % SECTOR:
            raise PlanError('MANIFEST_FORMAT', '%s: address/length must be 512-byte aligned and non-empty' % where)
        if rg.emmc_end > 0xFFFFFFFF:
            raise PlanError('MANIFEST_RANGE', '%s: 0x%x+0x%x wraps 32 bits' % (where, rg.emmc_address, rg.length))
        if rg.file_offset + rg.length > len(data):
            raise PlanError('MANIFEST_RANGE', '%s: file_offset 0x%x + length 0x%x beyond dump size 0x%x'
                            % (where, rg.file_offset, rg.length, len(data)))
        passes = r.get('read_passes')
        if not isinstance(passes, int) or passes < MIN_READ_PASSES or r.get('passes_identical') is not True:
            raise PlanError('MANIFEST_PASSES', '%s: needs read_passes >= %d with passes_identical true '
                                               '(the loader rs ignores read errors)' % (where, MIN_READ_PASSES))
        crcs = r.get('block_crc32')
        want_crcs = block_crcs(data[rg.file_offset:rg.file_offset + rg.length], bs)
        if not isinstance(crcs, list) or len(crcs) != len(want_crcs):
            raise PlanError('MANIFEST_BLOCK_CRC', '%s: expected %d block_crc32 values' % (where, len(want_crcs)))
        for j, (a, b) in enumerate(zip(crcs, want_crcs)):
            if not isinstance(a, str) or a.lower() != b:
                raise PlanError('MANIFEST_BLOCK_CRC', '%s block %d (eMMC 0x%x): crc32 %s != %s'
                                % (where, j, rg.emmc_address + j * bs, a, b))
        ranges.append(rg)
    for key, lo, hi in (('eMMC', lambda x: x.emmc_address, lambda x: x.emmc_end),
                        ('file', lambda x: x.file_offset, lambda x: x.file_offset + x.length)):
        s = sorted(ranges, key=lo)
        for a, b in zip(s, s[1:]):
            if lo(b) < hi(a):
                raise PlanError('MANIFEST_OVERLAP', 'ranges overlap in %s space: 0x%x..0x%x and 0x%x..0x%x'
                                % (key, lo(a), hi(a), lo(b), hi(b)))
    # optional fields written by adfu_ro (muse-app/inwatch/recovery/adfu_ro): refuse incomplete or failed dumps
    if 'status' in m and m.get('status') != 'COMPLETE':
        raise PlanError('MANIFEST_STATUS', 'manifest status %r is not COMPLETE' % m.get('status'))
    ver = m.get('verify')
    if ver is not None and (not isinstance(ver, dict) or ver.get('result') != 'PASS'):
        raise PlanError('MANIFEST_VERIFY', 'the dumper\'s own verification did not PASS: %r'
                        % (ver.get('result') if isinstance(ver, dict) else ver))
    unw = m.get('unwitnessed_sectors', [])
    if not isinstance(unw, list):
        raise PlanError('MANIFEST_FORMAT', 'unwitnessed_sectors must be a list')
    unwitnessed = []
    for u in unw:
        try:
            a = int(u, 0) if isinstance(u, str) else u
        except ValueError:
            a = None
        if not isinstance(a, int) or isinstance(a, bool) or a < 0 or a % SECTOR:
            raise PlanError('MANIFEST_FORMAT', 'unwitnessed_sectors: bad entry %r' % (u,))
        unwitnessed.append(a)
    return Dump(dpath, data, got, mpath, sha256_hex(mraw), tuple(ranges), tuple(sorted(unwitnessed)))
