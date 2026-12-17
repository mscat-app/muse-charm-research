"""Wire format, re-implemented from the actions-adfu description and private notes.

Only a frozen whitelist of operations can be encoded:

  boot ROM (CBW "USBC" / CSW "USBS"):
    inquiry    0xCC
    ram_write  0xCD/0x13  - only inside LOADER_RAM_WINDOW (puts the loader image into RAM)
    ram_read   0xCD/0x93  - only inside LOADER_RAM_WINDOW (loader read-back check)
    run        0xCD/0x20  - only entry LOADER_ENTRY

  boot ROM, profile "romstub" (step G4R, ROM-only read stub; replaces the loader windows above):
    ram_write  only inside ROMSTUB_WRITE_WINDOW (stub code + parameter block), and the guard checks the data:
               the pinned stub image, or a parameter block with op PING/READ/RESET and READ inside the step's
               sector range
    ram_read   only inside ROMSTUB_READ_WINDOWS (stub code + parameter block, sector buffer)
    run        only entry ROMSTUB_ENTRY; the session never leaves the ROM stage

  leopard loader (16-byte raw command: [0:2] code, [2:4] sub, [4:8] length, [8:12] address):
    is  sub == 1 only           storage init, card/eMMC
    rs  sub == 0                storage read, byte address and length 512-aligned, length <= 0x4000
    af  sub == 1 only, t == 0   end of session = watchdog reset

Anything else raises ForbiddenOpcode before any byte is built. This module contains no constant and no
helper for any storage-modifying loader command. Step G6 (canary.py) is the only exception in the package: the
guard below can delegate ONE non-whitelisted loader command to a write policy (profile "g6" only), and checks
on its own that it targets only the allow-listed block constants.G6_TARGETS.
"""
import struct

from . import constants as C


class ForbiddenOpcode(ValueError):
    """Raised for any operation outside the frozen whitelist."""


class BadArgument(ValueError):
    """Raised for a whitelisted operation with arguments outside its allowed range."""


# ------------------------------------------------------------------ checksums
def _crc8_table(poly=0x31):
    t = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = ((c << 1) ^ poly) & 0xFF if c & 0x80 else (c << 1) & 0xFF
        t.append(c)
    return tuple(t)


def _crc16_table(poly=0x1021):
    t = []
    for i in range(256):
        c = i << 8
        for _ in range(8):
            c = ((c << 1) ^ poly) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
        t.append(c)
    return tuple(t)


_CRC8_T = _crc8_table()
_CRC16_T = _crc16_table()


def crc8(data, crc=0):
    """Loader header CRC-8, poly 0x31, init 0, MSB first."""
    for b in data:
        crc = _CRC8_T[crc ^ b]
    return crc


def crc16(data, crc=0):
    """Loader payload CRC-16/XMODEM, poly 0x1021, init 0."""
    for b in data:
        crc = (_CRC16_T[(crc >> 8) ^ b] ^ (crc << 8)) & 0xFFFF
    return crc


# ------------------------------------------------------------------ boot ROM stage
ROM_OPS = frozenset({"inquiry", "ram_write", "ram_read", "run"})
_ROM_INQUIRY_LEN = 11
CBW_LEN = 31
CSW_LEN = 13


def _in_loader_window(address, length):
    lo, hi = C.LOADER_RAM_WINDOW
    return lo <= address and length >= 0 and address + length <= hi


def _cbw(tag, data_len, direction_in, cb):
    cb = bytes(cb).ljust(16, b"\0")
    return b"USBC" + struct.pack("<IIBBB", tag & 0xFFFFFFFF, data_len, 0x80 if direction_in else 0, 0, 16) + cb


ROM_PROFILES = ("loader", "romstub")
GUARD_PROFILES = ROM_PROFILES + ("g6",)        # g6: ROM stage as "loader", plus the canary write policy


def _in_any(address, length, windows):
    return any(lo <= address and length >= 0 and address + length <= hi for lo, hi in windows)


def encode_rom(op, tag, address=0, length=0, profile="loader"):
    """Build one 31-byte CBW for a whitelisted ROM operation.

    profile "loader" (default): RAM access in the loader window, run at the loader entry.
    profile "romstub": RAM writes in the stub write window, reads in the stub read windows, run at the stub entry."""
    if profile not in ROM_PROFILES:
        raise ForbiddenOpcode("unknown ROM profile %r" % (profile,))
    if type(op) is not str or op not in ROM_OPS:
        raise ForbiddenOpcode("ROM operation %r is not in the read-only whitelist" % (op,))
    for v in (tag, address, length):
        if type(v) is not int:
            raise BadArgument("ROM command fields must be plain integers")
    cb = bytearray(16)
    if op == "inquiry":
        cb[0] = 0xCC
        struct.pack_into("<H", cb, 7, _ROM_INQUIRY_LEN)
        return _cbw(tag, _ROM_INQUIRY_LEN, True, cb)
    if op == "run":
        entry = C.LOADER_ENTRY if profile == "loader" else C.ROMSTUB_ENTRY
        if address != entry or length != 0:
            raise BadArgument("ROM run only at the %s entry 0x%08x" % (profile, entry))
        cb[0], cb[1] = 0xCD, 0x20
        struct.pack_into("<I", cb, 9, address)
        return _cbw(tag, 0, False, cb)
    # ram_write / ram_read: the profile's RAM window only, at most one ROM chunk
    if profile == "loader":
        inside = _in_loader_window(address, length)
    elif op == "ram_write":
        inside = _in_any(address, length, (C.ROMSTUB_WRITE_WINDOW,))
    else:
        inside = _in_any(address, length, C.ROMSTUB_READ_WINDOWS)
    if not (0 < length <= C.ROM_CHUNK) or not inside:
        raise BadArgument("ROM %s 0x%08x+0x%x outside the %s window" % (op, address, length, profile))
    cb[0] = 0xCD
    cb[1] = 0x13 if op == "ram_write" else 0x93
    struct.pack_into("<II", cb, 5, length, address)
    return _cbw(tag, length, op == "ram_read", cb)


def parse_csw(raw):
    """Return the CSW status byte; raise on a malformed CSW."""
    if len(raw) != CSW_LEN or raw[:4] != b"USBS":
        raise IOError("bad CSW: %s" % bytes(raw).hex())
    return raw[12]


# ------------------------------------------------------------------ loader framed packets (handshake)
PKT_DATA, PKT_ACK = 1, 5


def frame_header(ptype, chan, seq, length, code):
    h = struct.pack("<BBHB", ptype, ((chan & 0xF) << 4) | (seq & 0xF), length, code)
    return h + bytes([crc8(h)])


def parse_frame_header(raw):
    if len(raw) != 6:
        raise IOError("short loader header: %s" % bytes(raw).hex())
    if crc8(raw[:5]) != raw[5]:
        raise IOError("loader header CRC mismatch: %s" % bytes(raw).hex())
    ptype, b1, length, code = struct.unpack_from("<BBHB", raw)
    return ptype, b1 >> 4, b1 & 0xF, length, code


def frame_ack(code=0):
    return frame_header(PKT_ACK, 0, 0, 0, code)


CONNECT_REQUEST = b"c" * 16


# ------------------------------------------------------------------ loader raw commands
# The frozen whitelist. Keys are the two ASCII command letters as sent on the wire.
LOADER_OPS = frozenset({b"is", b"rs", b"af"})


def _check_is(sub, length, address):
    if sub != C.STORAGE_SUB_CARD:
        raise BadArgument("'is' only with sub=1 (card/eMMC); sub=0 selects SPI NOR, sub>=5 crashes the loader")
    if length or address:
        raise BadArgument("'is' takes no length/address")


def _check_rs(sub, length, address):
    if sub != 0:
        raise BadArgument("'rs' takes no sub argument")
    if not (0 < length <= C.RS_MAX) or length % C.SECTOR:
        raise BadArgument("'rs' length must be a multiple of 512 in 1..0x4000 (got 0x%x)" % length)
    if address % C.SECTOR or address < 0 or address + length > C.U32_LIMIT:
        raise BadArgument("'rs' address must be 512-aligned and inside 32 bits (got 0x%x)" % address)


def _check_af(sub, length, address):
    if sub != C.AF_SUB_REBOOT:
        raise BadArgument("'af' only with sub=1 (watchdog reset); sub=0 hangs the watch, sub=2 powers off")
    if length or address:
        raise BadArgument("'af' only with t=0 (230 ms delay)")


_RULES = {b"is": _check_is, b"rs": _check_rs, b"af": _check_af}


def _opcode_bytes(opcode):
    if isinstance(opcode, str):
        try:
            opcode = opcode.encode("ascii")
        except UnicodeEncodeError:
            raise ForbiddenOpcode("non-ASCII loader opcode")
    if not isinstance(opcode, (bytes, bytearray)):
        raise ForbiddenOpcode("loader opcode must be bytes or str")
    return bytes(opcode)


def encode_loader(opcode, sub=0, length=0, address=0):
    """Build one 16-byte loader command. Rejects every opcode outside LOADER_OPS before building bytes."""
    op = _opcode_bytes(opcode)
    if op not in LOADER_OPS:
        raise ForbiddenOpcode("loader opcode %r is not in the read-only whitelist %s"
                              % (op, sorted(x.decode() for x in LOADER_OPS)))
    for v in (sub, length, address):
        if type(v) is not int:                      # exact int: no bool, no subclass with odd __index__
            raise BadArgument("loader command fields must be plain integers")
    _RULES[op](sub, length, address)
    return op + struct.pack("<HIII", sub, length, address, 0)


def decode_loader(pkt):
    """Split a 16-byte loader command (used by the mock and by tests)."""
    if len(pkt) != 16:
        raise ValueError("loader command must be 16 bytes")
    sub, length, address, extra = struct.unpack_from("<HIII", pkt, 2)
    return bytes(pkt[:2]), sub, length, address, extra


def loader_status(raw):
    """Decode the 4-byte status `AA 00 00 s` (loader 0x2ff74a64)."""
    if len(raw) != 4:
        raise IOError("loader status must be 4 bytes, got %d" % len(raw))
    return struct.unpack("<I", raw)[0]


# ------------------------------------------------------------------ ROM-only stub (G4R) payload policy
class RomStubPolicy:
    """What a G4R session may put into RAM: the pinned stub image at its base, and parameter blocks.

    Parameter block (romstub.h struct rs_params, 18 little-endian words, written whole at ROMSTUB_PARAM):
    magic, op, lba, count, chunk, seq, then the output fields (status = RUNNING, the rest 0).
    PING and RESET carry lba = count = chunk = 0; READ needs lo <= lba, lba + count <= hi (sectors),
    1 <= count <= 80, chunk <= count."""

    def __init__(self, stub_image, sector_range):
        stub_image = bytes(stub_image)
        if not 0 < len(stub_image) <= C.ROMSTUB_CODE_MAX:
            raise BadArgument("stub image size %d outside 1..0x%x" % (len(stub_image), C.ROMSTUB_CODE_MAX))
        lo, hi = sector_range
        if not (type(lo) is int and type(hi) is int and 0 <= lo < hi <= C.U32_LIMIT // C.SECTOR):
            raise BadArgument("bad sector range")
        self.stub = stub_image
        self.sector_range = (lo, hi)

    def check_payload(self, address, data):
        data = bytes(data)
        base = C.ROMSTUB_BASE
        if address == C.ROMSTUB_PARAM:
            return self._check_params(data)
        if base <= address and address + len(data) <= base + len(self.stub):
            if data != self.stub[address - base:address - base + len(data)]:
                raise ForbiddenOpcode("outbound guard: stub-code write differs from the pinned stub image")
            return
        raise ForbiddenOpcode("outbound guard: RAM write at 0x%08x+0x%x is neither the stub image nor the "
                              "parameter block" % (address, len(data)))

    def _check_params(self, data):
        if len(data) != C.ROMSTUB_PARAM_SIZE:
            raise ForbiddenOpcode("outbound guard: parameter block must be written whole (0x%x bytes)"
                                  % C.ROMSTUB_PARAM_SIZE)
        w = struct.unpack("<18I", data)
        magic, op, lba, count, chunk, _seq, status = w[:7]
        if magic != C.ROMSTUB_MAGIC or status != C.ROMSTUB_STATUS_RUNNING or any(w[7:]):
            raise ForbiddenOpcode("outbound guard: malformed stub parameter block")
        if op in (C.ROMSTUB_OP_PING, C.ROMSTUB_OP_RESET):
            if lba or count or chunk:
                raise ForbiddenOpcode("outbound guard: PING/RESET take no sector arguments")
            return
        if op != C.ROMSTUB_OP_READ:
            raise ForbiddenOpcode("outbound guard: stub op %d is not PING/READ/RESET" % op)
        lo, hi = self.sector_range
        if not (1 <= count <= C.ROMSTUB_MAX_SECTORS and chunk <= count and lo <= lba and lba + count <= hi):
            raise ForbiddenOpcode("outbound guard: stub READ lba 0x%x count %d chunk %d outside sectors 0x%x..0x%x"
                                  % (lba, count, chunk, lo, hi))


# ------------------------------------------------------------------ outbound guard (defence in depth)
class OutboundGuard:
    """Checks EVERY byte string handed to a transport, independently of the encoders above.

    Even if a future code path wrote raw bytes to the transport, nothing outside the whitelist can leave the
    host. Accepted, by stage:

      rom     a 31-byte CBW that re-encodes byte-for-byte with encode_rom() (inquiry, ram_write/ram_read in
              the loader window, run at the loader entry); or the data phase that immediately follows an
              accepted ram_write CBW, with exactly the announced length. The run CBW switches to `loader`.
      loader  CONNECT_REQUEST (16 x 'c'), frame_ack(0), or a 16-byte command that re-encodes byte-for-byte
              with encode_loader() (is sub=1, rs, af sub=1 t=0).

    Profile "romstub" (G4R): ROM stage only, for the whole session. CBWs must re-encode with
    encode_rom(..., profile="romstub"); every RAM-write data phase must also pass RomStubPolicy (pinned stub image
    or a valid parameter block). The run CBW does NOT switch to the loader stage, so no loader packet can pass.

    Profile "g6" (step G6, canary.py): ROM stage as "loader". In the loader stage additionally ONE storage-write
    command may pass, and only if (a) its address/length is in constants.G6_TARGETS with sub = extra = 0 (checked
    here), (b) the write policy accepts the exact 16 bytes (pinned encoding, reference bytes set, write budget),
    and then every byte of its data phase must be accepted by the policy (byte-identical to the reference read
    earlier in the same session). Every rs must stay inside constants.G6_READ_SCOPE.

    Anything else raises ForbiddenOpcode and is not sent.
    """

    def __init__(self, stage="rom", allow_storage=True, profile="loader", romstub_policy=None, write_policy=None):
        if stage not in ("rom", "loader"):
            raise ValueError("guard stage must be 'rom' or 'loader'")
        if profile not in GUARD_PROFILES:
            raise ValueError("guard profile must be one of %s" % (GUARD_PROFILES,))
        if (profile == "romstub") != isinstance(romstub_policy, RomStubPolicy):
            raise ValueError("the romstub profile needs a RomStubPolicy, and only it takes one")
        if profile == "romstub" and (stage != "rom" or allow_storage):
            raise ValueError("the romstub profile starts in the ROM stage with allow_storage=False")
        if (profile == "g6") != (write_policy is not None):
            raise ValueError("the g6 profile needs a write policy, and only it takes one")
        if write_policy is not None:
            for name in ("check_command", "check_data", "abort_data", "observe_command"):
                if not callable(getattr(write_policy, name, None)):
                    raise ValueError("write policy lacks %s()" % name)
            if not allow_storage:
                raise ValueError("the g6 profile needs storage access")
        self.stage = stage
        self.allow_storage = allow_storage     # False (G3 round trip): 'is' and 'rs' are refused too
        self.profile = profile
        self.policy = romstub_policy
        self.write_policy = write_policy
        self._rom_profile = "romstub" if profile == "romstub" else "loader"
        self._payload_len = None
        self._payload_addr = None
        self._write_left = 0                   # bytes left in an accepted G6 storage-write data phase

    def check(self, data):
        data = bytes(data)
        if self._write_left:
            try:
                if self.stage != "loader" or not 0 < len(data) <= self._write_left:
                    raise ForbiddenOpcode("outbound guard: %d bytes do not fit the write data phase (%d left)"
                                          % (len(data), self._write_left))
                self.write_policy.check_data(data)
            except Exception:
                self._write_left = 0           # the data phase is abandoned: the loader times out (status 3)
                self.write_policy.abort_data()
                raise
            self._write_left -= len(data)
            return
        if self._payload_len is not None:
            n, self._payload_len = self._payload_len, None
            if self.stage == "rom" and len(data) == n:
                if self.policy is not None:
                    self.policy.check_payload(self._payload_addr, data)
                return
            raise ForbiddenOpcode("ROM RAM-write data phase of %d bytes, expected %d" % (len(data), n))
        if self.stage == "rom":
            self._check_rom(data)
        else:
            self._check_loader(data)

    def abandon_write(self):
        """The host gave up inside a G6 write data phase (transfer error): the loader times out (status 3, nothing
        written) and the next outbound bytes are checked as commands again, so 'af' can still be sent."""
        if self._write_left:
            self._write_left = 0
            self.write_policy.abort_data()

    def _check_rom(self, data):
        if len(data) != CBW_LEN or data[:4] != b"USBC":
            raise ForbiddenOpcode("outbound guard: not a whitelisted ROM CBW (%d bytes)" % len(data))
        tag = struct.unpack_from("<I", data, 4)[0]
        cb = data[15:31]
        if cb[0] == 0xCC:
            op, address, length = "inquiry", 0, 0
        elif cb[0] == 0xCD and cb[1] in (0x13, 0x93):
            op = "ram_write" if cb[1] == 0x13 else "ram_read"
            length, address = struct.unpack_from("<II", cb, 5)
        elif cb[0] == 0xCD and cb[1] == 0x20:
            op, address, length = "run", struct.unpack_from("<I", cb, 9)[0], 0
        else:
            raise ForbiddenOpcode("outbound guard: ROM opcode %02x/%02x is not whitelisted" % (cb[0], cb[1]))
        try:
            same = encode_rom(op, tag, address, length, self._rom_profile) == data   # also re-runs every range check
        except BadArgument as e:
            raise ForbiddenOpcode("outbound guard: %s" % e)
        if not same:
            raise ForbiddenOpcode("outbound guard: ROM CBW does not match the whitelisted encoding")
        if op == "ram_write":
            self._payload_len, self._payload_addr = length, address
        elif op == "run" and self._rom_profile == "loader":
            self.stage = "loader"

    def _check_loader(self, data):
        if data == CONNECT_REQUEST or data == frame_ack(0):
            return
        if len(data) != 16:
            raise ForbiddenOpcode("outbound guard: %d-byte write in the loader stage" % len(data))
        op, sub, length, address, extra = decode_loader(data)
        if op not in LOADER_OPS:
            return self._check_write_command(data, sub, length, address, extra)
        try:
            same = extra == 0 and encode_loader(op, sub, length, address) == data
        except BadArgument as e:
            raise ForbiddenOpcode("outbound guard: %s" % e)
        if not same:
            raise ForbiddenOpcode("outbound guard: loader command does not match the whitelisted encoding")
        if not self.allow_storage and op not in (b"af", "af"):
            raise ForbiddenOpcode("outbound guard: '%s' refused: this session may not touch storage (G3)" % op)
        if self.write_policy is not None:
            if op == b"rs":
                lo, hi = C.G6_READ_SCOPE
                if not (lo <= address and address + length <= hi):
                    raise ForbiddenOpcode("outbound guard: G6 read 0x%x+0x%x outside 0x%x..0x%x"
                                          % (address, length, lo, hi))
            self.write_policy.observe_command(op, sub, length, address)

    def _check_write_command(self, data, sub, length, address, extra):
        """Any 16-byte command outside is/rs/af. Without a write policy (every profile but g6) it is refused."""
        if self.write_policy is None:
            raise ForbiddenOpcode("outbound guard: loader opcode %r is not in the read-only whitelist %s"
                                  % (bytes(data[:2]), sorted(x.decode() for x in LOADER_OPS)))
        targets = getattr(self.write_policy, "targets", C.G6_TARGETS)
        if targets is not C.G6_TARGETS and targets is not C.G8_TARGETS:    # only the two fixed allow-lists
            raise ForbiddenOpcode("outbound guard: the write policy names an unknown allow-list")
        if (address, length) not in targets or sub or extra:
            raise ForbiddenOpcode("outbound guard: storage write 0x%x+0x%x (sub %d) is not on the %s allow-list"
                                  % (address, length, sub, "G6" if targets is C.G6_TARGETS else "G8"))
        n = self.write_policy.check_command(data)          # raises ForbiddenOpcode
        if n != length:
            raise ForbiddenOpcode("outbound guard: write policy announced %r data bytes, command says 0x%x"
                                  % (n, length))
        self._write_left = n
