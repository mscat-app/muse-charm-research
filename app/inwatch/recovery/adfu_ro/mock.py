"""In-process simulation of the boot ROM ADFU and the leopard loader, with a fake eMMC.

Behaviour follows private notes:
  * ROM: CBW/CSW; inquiry, RAM write/read, run. `run` starts the loader only if the RAM image carries the
    leopard entry literals; otherwise the mock "crashes" (no more replies).
  * Loader handshake as in actions-adfu connect_usb().
  * `is` sub=1 binds the card driver (status AA 00 00 00); other subs crash the mock.
  * `rs` reads through ONE 0x4000-byte buffer; a failed driver read leaves the buffer unchanged (whole or
    per sector) and the buffer is sent anyway, exactly like 0x2ff74ed8 which discards the driver result.
  * `af` sub=1 replies AA 00 00 00 and then resets (device gone); sub=0 hangs; sub=2 powers off.
  * Unknown 16-byte commands are recorded and ignored (the loader returns 5 and loops).
  * The G6 storage write (canary.WRITE_OPCODE, handler 0x2ff74e18, private notes): the data phase is
    received into the SAME 0x4000-byte buffer `rs` uses, in chunks of min(length, 0x4000); each complete chunk is
    written (driver result ignored, as at 0x2ff74eba), then one status AA 00 00 00 after the last chunk; a short
    receive sends status 3, writes nothing for that chunk, and later bytes are parsed as commands again.
    Written sectors go to an overlay (`self.overlay`, sector index -> 512 bytes) that reads see; every write is
    recorded in `self.writes`.
Every host->device command is recorded in `self.log`.
"""
import hashlib
import struct

from . import constants as C
from . import wire as W
from .canary import WRITE_OPCODE
from .transport import DeviceGone, Transport, TransportTimeout


class MockDevice:
    def __init__(self, image, packet_limit=None, rom_inquiry=b"MOCKADFU-11"):
        self.image = image
        self.packet_limit = packet_limit          # e.g. 64 to emulate short packets on every transfer
        self.state = "rom"                        # rom | handshake | loader | reset | hung | crashed | off
        self.ram = bytearray(C.LOADER_RAM_WINDOW[1] - C.LOADER_RAM_WINDOW[0])
        self.rom_inquiry = rom_inquiry
        self.out = []                             # queued IN transfers (bytes)
        self.log = []                             # recorded commands
        self._pending_ram_write = None
        self._hs = 0                              # handshake step
        self.driver = None                        # None | "card" | "card-uninit"
        self.buf = bytearray(C.RS_MAX)            # loader rs buffer 0x2ff7e510 (bss, zero)
        # ---- fault injection
        self.fail_reads = {}                      # card address -> remaining failure count (whole chunk)
        self.fail_sectors = {}                    # card address -> (remaining count, set of sector indexes)
        self.flip_reads = {}                      # card address -> remaining count of one-bit transfer errors
                                                  # (random position; models data corrupted in transit)
        self.timeout_on_in = set()                # IN read ordinal(s) that raise TransportTimeout (no data lost)
        self.partial_then_timeout = set()         # IN read ordinal(s) that return half, next read times out
        self.is_init_fails = False
        self.in_reads = 0
        self._force_timeout_next = False
        self._after_af = None
        # ---- G6 storage-write model and its fault injection
        self.overlay = {}                         # sector index -> 512 bytes (written or seeded content)
        self.writes = []                          # {"address", "length", "sha256", "data"} per driver write
        self._wdata = None                        # active data phase: {"address", "left", "chunk"}
        self.fail_writes = 0                      # next N driver writes fail: nothing stored (status still 0)
        self.corrupt_writes = 0                   # next N driver writes store one flipped byte
        self.busy_reads_after_write = 0           # after each write, this many card reads fail (card busy)
        self.short_receive_after = None           # data phase stops after this many bytes: status 3
        self.clock = None                         # G8: optional clock shared with the host-side pacer
        self.idle_budget_s = None                 # G8: loader receive idle budget; exceeded -> status 3 and the
                                                  # host's later bytes are parsed as commands (logged as stray)
        self.receive_waits_forever = False      # G8a: model a loader that waits indefinitely
        self._busy_left = 0

    def seed(self, address, data):
        """Test helper: put `data` at a sector-aligned storage address (beyond the image too)."""
        for i in range(0, len(data), C.SECTOR):
            self.overlay[(address + i) // C.SECTOR] = bytes(data[i:i + C.SECTOR]).ljust(C.SECTOR, b"\0")

    def storage(self, address, length):
        """Test helper: current storage content (image + overlay), zero beyond the image."""
        out = bytearray()
        for sec in range(address // C.SECTOR, (address + length + C.SECTOR - 1) // C.SECTOR):
            out += self._sector(sec)
        off = address % C.SECTOR
        return bytes(out[off:off + length])

    def _sector(self, sec):
        if sec in self.overlay:
            return self.overlay[sec]
        return bytes(self.image[sec * C.SECTOR:(sec + 1) * C.SECTOR]).ljust(C.SECTOR, b"\0")

    # ---------------------------------------------------------------- host -> device
    def host_write(self, data):
        data = bytes(data)
        if self.state in ("reset", "off"):
            raise DeviceGone("mock device is gone (%s)" % self.state)
        if self.state in ("hung", "crashed"):
            self.log.append({"stage": self.state, "op": "ignored", "len": len(data)})
            return
        if self.state == "rom":
            return self._rom(data)
        if self.state == "handshake":
            return self._handshake(data)
        if self._wdata is not None:
            return self._write_data(data)
        return self._loader(data)

    # ---------------------------------------------------------------- ROM
    def _rom(self, data):
        if self._pending_ram_write is not None:
            addr, n = self._pending_ram_write
            self._pending_ram_write = None
            if len(data) != n:
                self._csw(1)
                return
            o = addr - C.LOADER_RAM_WINDOW[0]
            self.ram[o:o + n] = data
            self._csw(0)
            return
        if len(data) != W.CBW_LEN or data[:4] != b"USBC":
            self.log.append({"stage": "rom", "op": "garbage", "len": len(data)})
            return
        cb = data[15:31]
        if cb[0] == 0xCC:
            n = struct.unpack_from("<H", cb, 7)[0]
            self.log.append({"stage": "rom", "op": "inquiry", "length": n})
            self.out.append(self.rom_inquiry[:n].ljust(n, b"\0"))
            self._csw(0)
            return
        if cb[0] == 0xCD and cb[1] in (0x13, 0x93):
            n, addr = struct.unpack_from("<II", cb, 5)
            op = "ram_write" if cb[1] == 0x13 else "ram_read"
            self.log.append({"stage": "rom", "op": op, "address": addr, "length": n})
            lo, hi = C.LOADER_RAM_WINDOW
            if not (lo <= addr and addr + n <= hi):
                self.state = "crashed"
                return
            if op == "ram_write":
                self._pending_ram_write = (addr, n)
            else:
                o = addr - lo
                self.out.append(bytes(self.ram[o:o + n]))
                self._csw(0)
            return
        if cb[0] == 0xCD and cb[1] == 0x20:
            entry = struct.unpack_from("<I", cb, 9)[0]
            self.log.append({"stage": "rom", "op": "run", "address": entry})
            self._csw(0)
            lit = struct.unpack_from("<III", self.ram, C.LOADER_SP_LITERAL_OFF)
            if (entry | 1) == C.LOADER_ENTRY and lit == (C.LOADER_SP, C.SCB_VTOR, C.LOADER_VTOR):
                self.state = "handshake"
            else:
                self.state = "crashed"
            return
        self.log.append({"stage": "rom", "op": "unknown-cb", "cb0": cb[0], "cb1": cb[1]})
        self._csw(2)

    def _csw(self, status):
        self.out.append(b"USBS" + struct.pack("<IIB", 0, 0, status))

    # ---------------------------------------------------------------- loader handshake
    def _frame(self, code, payload=b"", seq=0):
        self.out.append(W.frame_header(W.PKT_DATA, 0, seq, len(payload), code))
        if payload:
            self.out.append(struct.pack("<H", W.crc16(payload)))
            self.out.append(payload)

    def _handshake(self, data):
        if self._hs == 0 and data == W.CONNECT_REQUEST:
            self.log.append({"stage": "loader", "op": "connect"})
            self._frame(ord("c"))
            self._hs = 1
            return
        if data == W.frame_ack(0) and self._hs in (1, 2, 3):
            if self._hs == 1:
                self.out.append(W.frame_ack(0))
                self._frame(ord("r"), b"MOCKLOADER0014"[:14], seq=3)
                self._hs = 2
            elif self._hs == 2:
                self._frame(ord("o"), struct.pack("<I", C.LOADER_CHANNEL), seq=4)
                self._hs = 3
            else:
                self.state = "loader"
            return
        self.log.append({"stage": "loader", "op": "handshake-garbage", "len": len(data)})

    # ---------------------------------------------------------------- loader commands
    def _status(self, s):
        self.out.append(bytes([0xAA, 0, 0, s]))

    def _loader(self, data):
        if len(data) != 16:
            self.log.append({"stage": "loader", "op": "short-command", "len": len(data)})
            return
        op, sub, length, address, extra = W.decode_loader(data)
        rec = {"stage": "loader", "op": op.decode("latin1"), "sub": sub, "length": length, "address": address}
        self.log.append(rec)
        if op == b"is":
            if sub != C.STORAGE_SUB_CARD:
                self.state = "crashed"               # NOR/NULL driver: behaviour unknown, treat as fatal
                return
            if self.is_init_fails:
                self.driver = "card-uninit"
                self._status(1)
            else:
                self.driver = "card"
                self._status(0)
            return
        if op == b"rs":
            if self.driver is None:
                self.state = "crashed"               # NULL driver dereference (0x2ff74f08)
                return
            addr, left = address, length
            while left:
                n = min(left, C.RS_MAX)
                self._card_read(addr, n)
                payload = bytes(self.buf[:n])
                cnt = self.flip_reads.get(addr, 0)
                if cnt:
                    self.flip_reads[addr] = cnt - 1
                    p = bytearray(payload)
                    p[(len(p) // 2 + 97 * cnt) % len(p)] ^= 0x01     # a different byte each time
                    payload = bytes(p)
                self.out.append(payload)
                addr += n
                left -= n
            return
        if op == b"af":
            if sub == 1:
                self._status(0)
                self._after_af = "reset"
            elif sub == 2:
                self._status(0)
                self._after_af = "off"
            elif sub == 0:
                self._status(0)
                self._after_af = "hung"
            else:
                self._status(1)
            return
        if op == WRITE_OPCODE:
            if self.driver is None:
                self.state = "crashed"               # NULL driver dereference, as for rs
                return
            if not length:
                self._status(0)
                return
            self._wdata = {"address": address, "left": length, "chunk": bytearray(), "got": 0,
                           "last": self.clock() if self.clock else None}
            return
        # anything else: recorded above, ignored (loader returns 5)

    def _write_data(self, data):
        """Data phase of a storage write: bytes go into the rs buffer chunk by chunk (0x2ff74ea0)."""
        w = self._wdata
        if self.clock and self.idle_budget_s is not None:
            now = self.clock()
            if w["last"] is not None and now - w["last"] > self.idle_budget_s:
                self.log.append({"stage": "loader", "op": "write-receive-timeout", "received": w["got"]})
                self._wdata = None
                self._status(3)
                self.log.append({"stage": "loader", "op": "stray-data-as-command", "head": bytes(data[:2])})
                return
            w["last"] = now
        while data and self._wdata is not None:
            if self.short_receive_after is not None and w["got"] >= self.short_receive_after:
                self.log.append({"stage": "loader", "op": "write-short-receive", "received": w["got"]})
                self._wdata = None
                self.short_receive_after = None
                self._status(3)                      # 0x2ff74ec4: status 3, nothing written for this chunk
                if data:
                    self._loader(data)               # the rest is parsed as a command again
                return
            n = min(w["left"], C.RS_MAX)
            take = min(len(data), n - len(w["chunk"]))
            if self.short_receive_after is not None:
                take = min(take, self.short_receive_after - w["got"])
            part, data = data[:take], data[take:]
            o = len(w["chunk"])
            self.buf[o:o + len(part)] = part
            w["chunk"] += part
            w["got"] += len(part)
            if len(w["chunk"]) == n:
                self._card_write(w["address"], bytes(w["chunk"]))
                w["address"] += n
                w["left"] -= n
                w["chunk"] = bytearray()
                if not w["left"]:
                    self._wdata = None
                    self._status(0)                  # one status after the last chunk; driver result ignored
        if data:
            self._loader(data)

    def _card_write(self, addr, data):
        rec = {"address": addr, "length": len(data), "sha256": hashlib.sha256(data).hexdigest(), "stored": True}
        self.writes.append(rec)
        self._busy_left = self.busy_reads_after_write
        if self.fail_writes:
            self.fail_writes -= 1
            rec["stored"] = False
            return                                   # "mmc write error" printed, ignored by the handler
        if self.corrupt_writes:
            self.corrupt_writes -= 1
            d = bytearray(data)
            d[len(d) // 3] ^= 0x40
            data = bytes(d)
            rec["corrupted"] = True
        rec["data"] = data
        self.seed(addr - addr % C.SECTOR, data)

    def _card_read(self, addr, n):
        cnt = self.fail_reads.get(addr, 0)
        if cnt:
            self.fail_reads[addr] = cnt - 1
            return                                   # driver error: buffer unchanged
        if self._busy_left:
            self._busy_left -= 1
            return                                   # card still programming: CMD18 not answered
        if self.driver == "card-uninit":
            return
        sec = addr - (addr % C.SECTOR)
        nsec = (n + C.SECTOR - 1) // C.SECTOR
        data = b"".join(self._sector(sec // C.SECTOR + i) for i in range(nsec))
        partial = self.fail_sectors.get(addr)
        if partial and partial[0] > 0:
            self.fail_sectors[addr] = (partial[0] - 1, partial[1])
            for i in range(nsec):
                if i not in partial[1]:
                    self.buf[i * C.SECTOR:(i + 1) * C.SECTOR] = data[i * C.SECTOR:(i + 1) * C.SECTOR]
            return
        self.buf[:nsec * C.SECTOR] = data

    # ---------------------------------------------------------------- device -> host
    def host_read(self, max_len):
        if self.state in ("reset", "off"):
            raise DeviceGone("mock device is gone (%s)" % self.state)
        self.in_reads += 1
        if self._force_timeout_next:
            self._force_timeout_next = False
            raise TransportTimeout("mock: injected timeout after partial data")
        if self.in_reads in self.timeout_on_in:
            raise TransportTimeout("mock: injected timeout")
        if not self.out and self._wdata is not None and self.receive_waits_forever:
            raise TransportTimeout("mock: the loader is still receiving")
        if not self.out and self._wdata is not None:
            # the host stopped sending inside a write data phase: the loader's receive times out (~0.5 s idle,
            # 0x2ff74744), it sends status 3 and writes nothing for the chunk (0x2ff74ec4)
            self.log.append({"stage": "loader", "op": "write-receive-timeout", "received": self._wdata["got"]})
            self._wdata = None
            self._status(3)
        if not self.out:
            after = self._after_af
            if after:
                self.state = after
                self._after_af = None
                if after in ("reset", "off"):
                    raise DeviceGone("mock device reset")
            raise TransportTimeout("mock: nothing to read")
        head = self.out[0]
        n = min(max_len, len(head))
        if self.packet_limit:
            n = min(n, self.packet_limit)
        if self.in_reads in self.partial_then_timeout:
            n = max(1, min(n, len(head) // 2))
            self._force_timeout_next = True
        chunk, rest = head[:n], head[n:]
        if rest:
            self.out[0] = rest
        else:
            self.out.pop(0)
            if not self.out and self._after_af in ("reset", "off", "hung"):
                self.state = self._after_af
                self._after_af = None
        return chunk

    # ---------------------------------------------------------------- inspection helpers
    def loader_ops(self):
        return [r for r in self.log if r["stage"] == "loader" and r["op"] not in ("connect",)]


class MockTransport(Transport):
    kind = "mock"

    def __init__(self, device, guard_stage="rom", allow_storage=True, profile="loader", write_policy=None):
        Transport.__init__(self, guard_stage, allow_storage=allow_storage, profile=profile,
                           write_policy=write_policy)                        # same guard as the real transport
        self.device = device

    def _write(self, data, timeout_ms=5000):
        self.device.host_write(data)

    def read(self, max_len, timeout_ms=5000):
        return self.device.host_read(max_len)
