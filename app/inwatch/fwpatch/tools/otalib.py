"""Container helpers for the DT Ultra 4 Pro (Actions ATS3085S) OTA image, fw 1.77.1 C191 D2.

Layers (outer to inner), all reverse-derived from the stock image and Actions' public
build_ota_image.py (Apache-2.0); see ../README.md:

  outer AOTA  'AOTA' header (crc32 over header[8:0x200] + dir), 0x20-byte dir entries at 0x200,
              files from 0x400 padded to 512, data crc32 over the file area
    ota.xml   partition list: file_size / orig_size / checksum per file
    TEMP.bin  'LZMA' chunk chain (16-byte header + XZ stream, 256 KiB raw per chunk, preset 6, CRC64);
              ota.xml checksum = crc32(TEMP.bin itself), orig_size == file_size
      inner AOTA (same format)
        ota.xml   app.bin / sdfs.bin entries (checksum = crc32 of the raw file)
        app.bin   'ACTHHTCA' image header: img_size, img_chksum = ~sum32, hdr_chksum = ~sum32
        sdfs.bin
    sdfs_a/c/k.bin, mbrec.bin, param.bin   'LZMA' chunk chains; ota.xml checksum/orig_size
              describe the DECOMPRESSED data

This module is used by fwpatch.py (the builder). validate_ota.py deliberately does NOT import it.
Pure python3 stdlib.
"""
import lzma
import re
import struct
import zlib

AOTA_MAGIC = b'AOTA'
AOTA_HDR = '<4sIHHHHHHII36x'  # magic, hcrc, hver, hsize, fcnt, flag, diro, datao, dsize, dcrc
DIR_ENT = '<12s4xII4xI'       # name, offset, length, crc
LZMA_HDR = '<4sIII'           # 'LZMA', header size (16), compressed size, raw size
CHUNK_RAW = 0x40000
XZ_ARGS = dict(format=lzma.FORMAT_XZ, check=lzma.CHECK_CRC64, preset=6)
ACTH_MAGIC = b'ACTHHTCA'


def crc32(b):
    return zlib.crc32(b) & 0xffffffff


def align(n, a):
    return (n + a - 1) & ~(a - 1)


# ---------------------------------------------------------------- AOTA container
def aota_unpack(d):
    magic, hcrc, hver, hsize, fcnt, flag, diro, datao, dsize, dcrc = struct.unpack_from(AOTA_HDR, d, 0)
    if magic != AOTA_MAGIC:
        raise ValueError('not an AOTA container')
    entries = []
    for i in range(fcnt):
        name, off, length, crc = struct.unpack_from(DIR_ENT, d, diro + i * 0x20)
        data = d[off:off + length]
        if len(data) != length or crc32(data) != crc:
            raise ValueError('AOTA entry %r: bad length or crc32' % name)
        entries.append((name.rstrip(b'\0').decode(), data))
    dir_area = d[diro:datao]
    if crc32(d[8:diro] + dir_area) != hcrc:
        raise ValueError('AOTA header crc32 mismatch')
    if crc32(d[datao:dsize]) != dcrc:
        raise ValueError('AOTA data crc32 mismatch')
    return dict(hver=hver, hsize=hsize, flag=flag, diro=diro, datao=datao, dsize=dsize,
                ver_block=d[0x40:0x200], entries=entries, total=len(d))


def aota_pack(entries, flag, ver_block, hver=0x0100):
    """Same algorithm as Actions build_ota_image.py (and the previous run's aota_tool.py)."""
    file_data = bytearray()
    dir_data = bytearray()
    off = 0x400
    for name, data in entries:
        dir_data += struct.pack(DIR_ENT, name.encode(), off, len(data), crc32(data))
        pad = align(len(data), 512) - len(data)
        file_data += data + bytes(pad)
        off += len(data) + pad
    dir_data += bytes(align(len(dir_data), 512) - len(dir_data))
    head = struct.pack(AOTA_HDR, AOTA_MAGIC, 0, hver, 0x400, len(entries), flag, 0x200, 0x400, off,
                       crc32(bytes(file_data)))
    head += ver_block
    head += bytes(align(len(head), 512) - len(head))
    hcrc = crc32(head[8:] + dir_data)
    head = head[:4] + struct.pack('<I', hcrc) + head[8:]
    return bytes(head + dir_data + file_data)


# ---------------------------------------------------------------- 'LZMA' chunk chain
def lzma_decode(d):
    o, raw, chunks = 0, bytearray(), []
    while o < len(d):
        magic, hs, cs, rs = struct.unpack_from(LZMA_HDR, d, o)
        if magic != b'LZMA' or hs != 16:
            raise ValueError('bad LZMA chunk header at %#x' % o)
        r = lzma.decompress(d[o + hs:o + hs + cs], format=lzma.FORMAT_XZ)
        if len(r) != rs:
            raise ValueError('LZMA chunk raw size mismatch at %#x' % o)
        chunks.append((o, cs, rs))
        raw += r
        o += hs + cs
    if o != len(d):
        raise ValueError('trailing bytes after LZMA chain')
    return bytes(raw), chunks


def lzma_encode(raw):
    out = bytearray()
    for i in range(0, len(raw), CHUNK_RAW):
        r = raw[i:i + CHUNK_RAW]
        c = lzma.compress(r, **XZ_ARGS)
        out += struct.pack(LZMA_HDR, b'LZMA', 16, len(c), len(r)) + c
    return bytes(out)


# ---------------------------------------------------------------- ota.xml (text edits keep the vendor formatting)
_PART_RE = re.compile(r'\t<partition>\r?\n.*?</partition>\r?\n', re.S)  # vendor files use CRLF


def _blocks(xml):
    return [m for m in _PART_RE.finditer(xml)]


def xml_block_for(xml, file_name):
    hits = [m for m in _blocks(xml) if '<file_name>%s</file_name>' % file_name in m.group(0)]
    if len(hits) != 1:
        raise ValueError('ota.xml: %d partitions with file_name %s' % (len(hits), file_name))
    return hits[0]


def xml_set_file(xml, file_name, file_size, orig_size, checksum):
    m = xml_block_for(xml, file_name)
    blk = m.group(0)
    for tag, val in (('file_size', file_size), ('orig_size', orig_size), ('checksum', checksum)):
        blk, n = re.subn(r'<%s>0x[0-9a-fA-F]+</%s>' % (tag, tag), '<%s>%#x</%s>' % (tag, val, tag), blk)
        if n != 1:
            raise ValueError('ota.xml: %s missing for %s' % (tag, file_name))
    return xml[:m.start()] + blk + xml[m.end():]


def xml_remove_file(xml, file_name):
    m = xml_block_for(xml, file_name)
    xml = xml[:m.start()] + xml[m.end():]
    n = len(_blocks(xml))
    xml, k = re.subn(r'<partitionsNum>\d+</partitionsNum>', '<partitionsNum>%d</partitionsNum>' % n, xml)
    if k != 1:
        raise ValueError('ota.xml: partitionsNum missing')
    return xml


def xml_partitions(xml):
    out = []
    for m in _blocks(xml):
        blk = m.group(0)
        get = lambda t: re.search(r'<%s>(.*?)</%s>' % (t, t), blk).group(1)
        out.append(dict(type=get('type'), name=get('name'), file_id=int(get('file_id')), file_name=get('file_name'),
                        file_size=int(get('file_size'), 16), orig_size=int(get('orig_size'), 16),
                        checksum=int(get('checksum'), 16)))
    return out


# ---------------------------------------------------------------- ACTHHTCA image header
def nsum32(b):
    if len(b) % 4:
        raise ValueError('sum32 over a non-multiple of 4')
    return (~sum(struct.unpack('<%dI' % (len(b) // 4), b))) & 0xffffffff


def acth_fields(app):
    if app[:8] != ACTH_MAGIC:
        raise ValueError('no ACTHHTCA header')
    img_size, img_ck, hdr_ck = struct.unpack_from('<III', app, 0x18)
    hs = struct.unpack_from('<H', app, 0x24)[0]
    return dict(img_size=img_size, img_chksum=img_ck, hdr_chksum=hdr_ck, hdr_size=hs)


def acth_fix(app):
    """Recompute img_chksum and hdr_chksum for the current img_size (in place on a bytearray)."""
    hs = struct.unpack_from('<H', app, 0x24)[0]
    img_size = struct.unpack_from('<I', app, 0x18)[0]
    struct.pack_into('<I', app, 0x1c, nsum32(bytes(app[hs:hs + img_size])))
    struct.pack_into('<I', app, 0x20, 0)
    struct.pack_into('<I', app, 0x20, nsum32(bytes(app[:hs])))


# ---------------------------------------------------------------- param.bin partition table ('ACPT')
def partition_table(raw):
    if raw[:4] != b'ACPT':
        raise ValueError('no ACPT partition table')
    count, esize = struct.unpack_from('<HH', raw, 8)
    if esize != 24:
        raise ValueError('unexpected ACPT entry size')
    parts = []
    for i in range(count):
        o = 0x10 + i * 24
        name = raw[o:o + 8].rstrip(b'\0')
        typ, fid = raw[o + 8], raw[o + 9]
        off, size, foff = struct.unpack_from('<III', raw, o + 12)
        parts.append(dict(name=name.decode(), type=typ, file_id=fid, offset=off, size=size, file_offset=foff))
    return parts
