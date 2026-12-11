"""Python mirror of romstub.h (memory layout, parameter block, op/status codes).

tests/test_romstub.py parses romstub.h and checks that every value here matches it.
"""
import re
import struct
from pathlib import Path

HERE = Path(__file__).resolve().parent

RS_CODE_BASE = 0x2FF72000
RS_CODE_MAX = 0x800
RS_PARAM = 0x2FF72800
RS_BUF = 0x2FF73000
RS_BUF_SIZE = 0xA000
RS_SECTOR = 512
RS_MAX_SECTORS = RS_BUF_SIZE // RS_SECTOR
RS_DEFAULT_CHUNK = 16
RS_ENTRY = RS_CODE_BASE | 1
RS_WINDOW = (RS_CODE_BASE, RS_BUF + RS_BUF_SIZE)   # the only RAM the host tool may touch

BROM_API_CARD_READ = 0x194
BROM_ROM_END = 0x8000
BROM_RUN_FLAG = 0x2FF60AB1
BROM_LOOP_RET = 0x19F3
WD_CTL = 0x4000C020
WD_CTL_FEED = 0x1D
WD_CTL_RESET = 0x5F

RS_MAGIC = 0x42545352
RS_VERSION = 0x00010001
RS_POISON = 0x5AFE0000
RS_OP_PING, RS_OP_READ, RS_OP_RESET = 3, 1, 2
RS_ST_OK, RS_ST_BAD_MAGIC, RS_ST_BAD_ARGS, RS_ST_CARD_ERR, RS_ST_BAD_API, RS_ST_BAD_OP = 0, 1, 2, 3, 4, 5
RS_ST_RUNNING = 0xFFFFFFFF
RS_F_ROM_MATCH, RS_F_FLAG_CLEAR = 1, 2

# Values seen in the public leopard brom.hex (used by the host as a "same ROM" check after PING).
PUBLIC_ROM_CARD_READ_PTR = 0x1A91

PARAM_FIELDS = ("magic", "op", "lba", "count", "chunk", "seq", "status", "done_seq", "fail_lba",
                "card_ret", "crc32", "calls", "version", "api_ptr", "entry_lr", "flags",
                "run_flag_seen", "done_sectors")
RS_PARAM_SIZE = 4 * len(PARAM_FIELDS)
IN_FIELDS = 6   # magic..seq are written by the host; the rest is output


def pack_request(op, lba=0, count=0, chunk=0, seq=0, magic=RS_MAGIC):
    """Host -> device part of the block, with the output fields cleared."""
    vals = [magic, op, lba, count, chunk, seq] + [0] * (len(PARAM_FIELDS) - IN_FIELDS)
    vals[PARAM_FIELDS.index("status")] = RS_ST_RUNNING
    return struct.pack("<%dI" % len(PARAM_FIELDS), *vals)


def poison_sector(seq):
    """What one sector holds if READ with this seq poisoned it but card_read never wrote it."""
    return struct.pack("<I", (RS_POISON ^ seq) & 0xFFFFFFFF) * (RS_SECTOR // 4)


def unpack(raw):
    if len(raw) < RS_PARAM_SIZE:
        raise ValueError("short parameter block")
    return dict(zip(PARAM_FIELDS, struct.unpack_from("<%dI" % len(PARAM_FIELDS), raw)))


def parse_header(path=HERE / "romstub.h"):
    """#define NAME value pairs (numeric only) and struct rs_params field offsets from romstub.h."""
    text = Path(path).read_text()
    defs = {}
    for m in re.finditer(r"^#define\s+(\w+)\s+\(?(0x[0-9a-fA-F]+|\d+)u?\)?", text, re.M):
        defs[m.group(1)] = int(m.group(2), 0)
    fields = re.findall(r"unsigned int (\w+);\s*/\* (0x[0-9a-f]+)", text)
    return defs, [(n, int(o, 16)) for n, o in fields]
