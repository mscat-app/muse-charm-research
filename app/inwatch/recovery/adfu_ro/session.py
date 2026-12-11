"""ROM and loader clients built only on the whitelisted encoders in wire.py."""
import struct
import time

from . import constants as C
from . import wire as W
from .transport import PartialRead, TransportError, drain, read_exact


class SessionError(Exception):
    pass


class RomClient:
    def __init__(self, transport, log=print):
        self.t, self.tag, self.log = transport, 1, log

    def _tag(self):
        self.tag += 1
        return self.tag

    def _csw(self, timeout_ms=5000):
        st = W.parse_csw(read_exact(self.t, W.CSW_LEN, timeout_ms))
        return st

    def inquiry(self):
        self.t.write(W.encode_rom("inquiry", self._tag()))
        data = read_exact(self.t, 11)
        st = self._csw()
        if st != 0:
            raise SessionError("ROM inquiry CSW status %d" % st)
        return data

    def ram_write(self, address, blob):
        for off in range(0, len(blob), C.ROM_CHUNK):
            part = blob[off:off + C.ROM_CHUNK]
            self.t.write(W.encode_rom("ram_write", self._tag(), address + off, len(part)))
            self.t.write(part)
            st = self._csw()
            if st != 0:
                raise SessionError("ROM RAM write at 0x%08x: CSW status %d" % (address + off, st))

    def ram_read(self, address, length):
        out = bytearray()
        for off in range(0, length, C.ROM_CHUNK):
            n = min(C.ROM_CHUNK, length - off)
            self.t.write(W.encode_rom("ram_read", self._tag(), address + off, n))
            out += read_exact(self.t, n)
            st = self._csw()
            if st != 0:
                raise SessionError("ROM RAM read at 0x%08x: CSW status %d" % (address + off, st))
        return bytes(out)

    def run(self, entry):
        self.t.write(W.encode_rom("run", self._tag(), entry, 0))
        st = self._csw()
        if st != 0:
            raise SessionError("ROM run: CSW status %d" % st)


class LoaderClient:
    """Raw USB-mode loader client. After a successful run() the session MUST end with end_session()."""

    def __init__(self, transport, log=print):
        self.t, self.log = transport, log
        self.connected = False
        self.ended = False
        self.outstanding = 0          # bytes of an rs reply we have not read yet (to drain before af)

    def _packet(self, timeout_ms=2000):
        ptype, _chan, _seq, length, code = W.parse_frame_header(read_exact(self.t, 6, timeout_ms))
        payload = b""
        if length:
            want = struct.unpack("<H", read_exact(self.t, 2, timeout_ms))[0]
            payload = read_exact(self.t, length, timeout_ms)
            if W.crc16(payload) != want:
                raise SessionError("loader payload CRC mismatch during connect")
        return ptype, code, payload

    def connect(self):
        """16 x 'c' -> device 'c' -> ack -> device ack -> 'r' info -> ack -> 'o' channel 8 -> ack."""
        self.t.write(W.CONNECT_REQUEST)
        ptype, code, _ = self._packet()
        if (ptype, code) != (W.PKT_DATA, ord("c")):
            raise SessionError("expected connect, got type %d code 0x%02x" % (ptype, code))
        self.t.write(W.frame_ack(0))
        for _ in range(16):                                   # skip connect retransmissions
            ptype, code, _ = self._packet()
            if ptype == W.PKT_ACK:
                if code != 0:
                    raise SessionError("loader NAK 0x%02x during connect" % code)
                break
            if (ptype, code) != (W.PKT_DATA, ord("c")):
                raise SessionError("unexpected packet type %d code 0x%02x during connect" % (ptype, code))
        else:
            raise SessionError("no ack during connect")
        ptype, code, info = self._packet()
        if code != ord("r"):
            raise SessionError("expected info packet, got code 0x%02x" % code)
        self.t.write(W.frame_ack(0))
        ptype, code, chan = self._packet()
        if code != ord("o") or chan[:1] != bytes([C.LOADER_CHANNEL]):
            raise SessionError("expected open on channel 8, got code 0x%02x %s" % (code, chan.hex()))
        self.t.write(W.frame_ack(0))
        self.connected = True
        return info

    def storage_init_card(self):
        self.t.write(W.encode_loader(b"is", sub=C.STORAGE_SUB_CARD))
        st = W.loader_status(read_exact(self.t, 4, 10000))
        if st != C.LOADER_STATUS_OK:
            raise SessionError("'is' sub=1 failed: status 0x%08x (card init failed; do not read)" % st)
        return st

    def storage_read(self, address, length, timeout_ms=5000):
        """One rs command (length <= 0x4000). Raises PartialRead; self.outstanding then holds the remainder."""
        pkt = W.encode_loader(b"rs", length=length, address=address)
        self.t.write(pkt)
        self.outstanding = length
        try:
            data = read_exact(self.t, length, timeout_ms)
        except PartialRead as e:
            self.outstanding = length - len(e.data)
            raise
        self.outstanding = 0
        return data

    def resync(self, timeout_ms=3000):
        """Finish an interrupted rs reply (the loader blocks in usb_send until the host reads), then drain."""
        got = b""
        if self.outstanding:
            try:
                got = read_exact(self.t, self.outstanding, timeout_ms)
            except PartialRead as e:
                got = e.data
            self.outstanding = 0
        dropped = drain(self.t)
        return len(got) + dropped

    def end_session(self):
        """af sub=1: status AA 00 00 00, then ~230 ms later WD_CTL=0x5f (watchdog reset). Writes nothing."""
        if self.outstanding:
            self.resync()
        self.t.write(W.encode_loader(b"af", sub=C.AF_SUB_REBOOT))
        st = W.loader_status(read_exact(self.t, 4, 5000))
        if st != C.LOADER_STATUS_OK:
            raise SessionError("'af' sub=1 returned status 0x%08x" % st)
        self.ended = True
        return st


DANGER_TEXT = (
    "\n*** The loader may still be running with the watchdog DISABLED (loader 0x2ff7244e). ***\n"
    "  * Do NOT unplug USB: the loader would leave its loop and spin at 0x2ff72536 (hang).\n"
    "  * Re-run:  python3 -m adfu_ro end-session --real --i-have-user-approval-for-G4 (or -G5)\n"
    "    to send 'af' sub=1 (reboot) from a new process (UNPROVEN that reopening works).\n"
    "  * Last resorts: PMU power-key long press (8/12 s, UNPROVEN on this unit) or battery drain.\n")


def start_loader(rom, loader_blob, sleep=time.sleep, log=print, on_run=None):
    """ROM stage: inquiry, RAM write, read-back compare, run. Returns the inquiry bytes.

    on_run() is called just BEFORE the run CBW is written: from that moment the loader may be running (the ROM
    sends the run CSW before it jumps, static2/rom_stub.md), even if reading the CSW fails afterwards, so the
    caller must treat the session as started and end it with 'af' sub=1."""
    info = rom.inquiry()
    log("ROM inquiry: %r" % (info,))
    rom.ram_write(C.LOADER_LOAD_ADDR, loader_blob)
    back = rom.ram_read(C.LOADER_LOAD_ADDR, len(loader_blob))
    if back != loader_blob:
        raise SessionError("loader read-back mismatch; loader NOT started (device stays in ROM ADFU)")
    log("loader written to RAM 0x%08x (%d bytes), read back and verified" % (C.LOADER_LOAD_ADDR, len(loader_blob)))
    if on_run is not None:
        on_run()
    rom.run(C.LOADER_ENTRY)
    sleep(0.1)
    return info


def safe_end(loader, log=print):
    """Try hard to end the session with af sub=1. Returns True on success.

    If the loader handshake never completed (or the first 'af' got no answer), the loader may still sit in its
    connect loop (no timeout, static2/loader_af.md section 3), where a raw 'af' is not parsed. So the handshake
    is (re)tried first in those cases; it only uses the whitelisted 16 x 'c' and ack frames. Sent to a loader
    that is already in its command loop, 'cc..' is an unknown code (dispatcher returns 5, PROVEN 0x2ff749c2) and
    is ignored."""
    for attempt in range(3):
        try:
            loader.resync()
            if not loader.connected or attempt == 2:
                try:
                    loader.connect()
                    log("loader handshake (re)done before 'af'")
                except (TransportError, SessionError, IOError) as e:
                    log("handshake before 'af' failed (%s); sending 'af' anyway" % e)
                    loader.resync()
            loader.end_session()
            log("session ended: 'af' sub=1 acknowledged; the watch should reset in ~0.25 s")
            return True
        except (IOError, SessionError) as e:          # IOError covers TransportError and bad frames
            log("end-session attempt %d failed: %s" % (attempt + 1, e))
    log(DANGER_TEXT)
    return False
