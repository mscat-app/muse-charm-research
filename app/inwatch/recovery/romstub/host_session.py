#!/usr/bin/env python3
"""Host side of the ROM-only read stub (offline; no real-device backend on purpose).

Speaks only the boot ROM's own ADFU commands (Actions CBW "USBC" framing, bulk OUT 0x02 / IN 0x81):
    0xCD/0x13  RAM write   len = CBW[20:24], address = CBW[24:28], data phase OUT
    0xCD/0x93  RAM read    same layout, data phase IN
    0xCD/0x20  run         entry = CBW[24:28]
No loader is uploaded, so none of the loader's storage commands exist on this path, and nothing
here can build them. Every RAM address is confined to the stub window RS_WINDOW
(0x2ff72000..0x2ff7d000); the run entry must be RS_ENTRY.

Session (RomStubReader):
    upload()     write build/romstub.bin to RS_CODE_BASE, read it back, compare
    ping()       op PING: check entry LR == 0x19f3 and API slot == 0x1a91 (same ROM as the public
                 brom.hex); READ is refused until a matching PING unless allow_unknown_rom=True
    read_block() op READ of <= 80 sectors: write params, run, read params, read buffer, check
                 done_seq, status, done_sectors and zlib CRC-32 against the device's CRC; a sector
                 still holding the run's poison pattern (RS_POISON ^ seq) was never written: error
    read_range() every block read twice in separate runs and compared byte for byte
    leave()      op RESET (watchdog reset, same value the ROM and the app use)

The Link object must provide write(bytes) and read(n, timeout_ms). Tests use
emu_romstub.FakeRomDevice (unicorn + public BROM). `plan` prints the transfers for a range.

usage:
    host_session.py plan --lba 0x80 --count 0x40
"""
import argparse
import struct
import sys
import time
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import layout as L  # noqa: E402

ALLOWED_CB = {(0xCD, 0x13), (0xCD, 0x93), (0xCD, 0x20)}
XFER = 4096          # bytes per RAM transfer, as the vendor tool uses for the ROM stage
RUN_TIMEOUT_MS = 10000
RESULT_POLLS = 40    # extra reads of the result block if the first one was answered before the stub ran
POLL_SLEEP_S = 0.05


class RomStubError(Exception):
    pass


def _in_window(addr, n):
    lo, hi = L.RS_WINDOW
    return n > 0 and lo <= addr and addr + n <= hi


def cbw(tag, data_len, direction_in, cb16):
    cb16 = bytes(cb16)
    if len(cb16) != 16 or (cb16[0], cb16[1]) not in ALLOWED_CB:
        raise RomStubError("refusing to build a CBW outside the ROM read/run whitelist")
    return b"USBC" + struct.pack("<IIBBB", tag, data_len, 0x80 if direction_in else 0, 0, 16) + cb16


def ram_cb(sub, addr, n):
    cb = bytearray(16)
    cb[0], cb[1] = 0xCD, sub
    struct.pack_into("<II", cb, 5, n, addr)       # CBW bytes 20..27
    return cb


def run_cb(entry):
    cb = bytearray(16)
    cb[0], cb[1] = 0xCD, 0x20
    struct.pack_into("<I", cb, 9, entry)          # CBW bytes 24..27 (ROM skips 17..23)
    return cb


def parse_csw(raw):
    if len(raw) != 13 or raw[:4] != b"USBS":
        raise RomStubError("bad CSW %s" % bytes(raw).hex())
    return raw[12]


class RomOps:
    """The three ROM commands, each confined to the stub window."""

    def __init__(self, link):
        self.link, self.tag = link, 0x100

    def _tag(self):
        self.tag += 1
        return self.tag

    def write_ram(self, addr, data):
        if not _in_window(addr, len(data)):
            raise RomStubError("RAM write outside the stub window: %#x+%#x" % (addr, len(data)))
        for off in range(0, len(data), XFER):
            part = data[off:off + XFER]
            self.link.write(cbw(self._tag(), len(part), False, ram_cb(0x13, addr + off, len(part))))
            self.link.write(part)
            if parse_csw(self.link.read(13)) != 0:
                raise RomStubError("ROM RAM write failed at %#x" % (addr + off))

    def read_ram(self, addr, n, timeout_ms=5000):
        if not _in_window(addr, n):
            raise RomStubError("RAM read outside the stub window: %#x+%#x" % (addr, n))
        out = bytearray()
        for off in range(0, n, XFER):
            k = min(XFER, n - off)
            self.link.write(cbw(self._tag(), k, True, ram_cb(0x93, addr + off, k)))
            out += self.link.read(k, timeout_ms=timeout_ms)
            if parse_csw(self.link.read(13)) != 0:
                raise RomStubError("ROM RAM read failed at %#x" % (addr + off))
        return bytes(out)

    def run(self, entry):
        if entry != L.RS_ENTRY:
            raise RomStubError("run entry must be the stub entry %#x" % L.RS_ENTRY)
        self.link.write(cbw(self._tag(), 0, False, run_cb(entry)))
        if parse_csw(self.link.read(13)) != 0:
            raise RomStubError("ROM run command failed")


class RomStubReader:
    def __init__(self, link, stub_bytes, allow_unknown_rom=False, sleep=time.sleep):
        if not 0 < len(stub_bytes) <= L.RS_CODE_MAX:
            raise RomStubError("stub image size %d outside 1..%d" % (len(stub_bytes), L.RS_CODE_MAX))
        self.ops = RomOps(link)
        self.stub = bytes(stub_bytes)
        self.seq = 0
        self.rom_ok = False
        self.allow_unknown_rom = allow_unknown_rom
        self.sleep = sleep
        self.log = []

    def upload(self):
        self.ops.write_ram(L.RS_CODE_BASE, self.stub)
        back = self.ops.read_ram(L.RS_CODE_BASE, len(self.stub))
        if back != self.stub:
            raise RomStubError("stub read-back mismatch")
        self.log.append(("upload", len(self.stub)))

    def _call(self, op, lba=0, count=0, chunk=0):
        self.seq = (self.seq + 1) & 0xFFFFFFFF
        self.ops.write_ram(L.RS_PARAM, L.pack_request(op, lba, count, chunk, self.seq))
        self.ops.run(L.RS_ENTRY)
        # The stub masks the USB interrupt while it works, so this read is normally answered when it
        # is done. If the ROM served it in the short gap between the run CSW and the loop launching
        # the stub (the ROM finishes each RAM transfer inside its IRQ, so no DMA overlap), it returns
        # the block as the host wrote it (done_seq 0): read it again.
        for poll in range(RESULT_POLLS + 1):
            p = L.unpack(self.ops.read_ram(L.RS_PARAM, L.RS_PARAM_SIZE, timeout_ms=RUN_TIMEOUT_MS))
            if p["done_seq"] == self.seq and p["status"] != L.RS_ST_RUNNING:
                break
            self.log.append(("poll", self.seq, poll))
            self.sleep(POLL_SLEEP_S)
        else:
            raise RomStubError("stub did not complete (done_seq %#x, want %#x)" % (p["done_seq"], self.seq))
        if p["version"] != L.RS_VERSION:
            raise RomStubError("unexpected stub version %#x" % p["version"])
        return p

    def ping(self):
        p = self._call(L.RS_OP_PING)
        self.rom_ok = (p["status"] == L.RS_ST_OK and p["entry_lr"] == L.BROM_LOOP_RET
                       and p["api_ptr"] == L.PUBLIC_ROM_CARD_READ_PTR
                       and p["flags"] & L.RS_F_FLAG_CLEAR and p["run_flag_seen"] == 0xFF)
        self.log.append(("ping", p["entry_lr"], p["api_ptr"], p["flags"]))
        return p

    def read_block(self, lba, count, chunk=0):
        if not (self.rom_ok or self.allow_unknown_rom):
            raise RomStubError("PING did not match the public ROM; READ refused")
        if not 1 <= count <= L.RS_MAX_SECTORS:
            raise RomStubError("count must be 1..%d" % L.RS_MAX_SECTORS)
        p = self._call(L.RS_OP_READ, lba, count, chunk)
        if p["status"] != L.RS_ST_OK:
            raise RomStubError("READ lba %#x: status %d, fail_lba %#x, card_ret %#x"
                               % (lba, p["status"], p["fail_lba"], p["card_ret"]))
        if p["done_sectors"] != count:
            raise RomStubError("READ lba %#x: %d sectors done, %d wanted" % (lba, p["done_sectors"], count))
        data = self.ops.read_ram(L.RS_BUF, count * L.RS_SECTOR)
        if zlib.crc32(data) != p["crc32"]:
            raise RomStubError("READ lba %#x: USB copy CRC %#x != device CRC %#x"
                               % (lba, zlib.crc32(data), p["crc32"]))
        poison = L.poison_sector(self.seq)
        stale = [lba + i for i in range(count) if data[i * L.RS_SECTOR:(i + 1) * L.RS_SECTOR] == poison]
        if stale:
            raise RomStubError("READ lba %#x: %d sector(s) not written by card_read (still poisoned), "
                               "first lba %#x" % (lba, len(stale), stale[0]))
        return data, p["crc32"]

    def read_range(self, lba, count, block=L.RS_MAX_SECTORS, retries=2, progress=None):
        """Read [lba, lba+count) sectors; each block twice in separate runs, compared."""
        out = bytearray()
        done = 0
        while done < count:
            n = min(block, count - done)
            for attempt in range(retries + 1):
                a, ca = self.read_block(lba + done, n)
                b, cb_ = self.read_block(lba + done, n)
                if a == b and ca == cb_:
                    break
                self.log.append(("mismatch", lba + done, n, attempt))
            else:
                raise RomStubError("blocks at lba %#x differ on %d double reads" % (lba + done, retries + 1))
            out += a
            done += n
            if progress:
                progress(done, count)
        self.log.append(("range", lba, count, zlib.crc32(out)))
        return bytes(out)

    def leave(self):
        """Watchdog reset out of ADFU. The run CSW arrives before the stub runs; nothing after."""
        self.seq = (self.seq + 1) & 0xFFFFFFFF
        self.ops.write_ram(L.RS_PARAM, L.pack_request(L.RS_OP_RESET, seq=self.seq))
        self.ops.run(L.RS_ENTRY)
        self.log.append(("reset",))


class PlanLink:
    """Prints host->device transfers and plays an always-successful device (dry run)."""

    CSW_OK = b"USBS" + bytes(9)

    def __init__(self, stub, out=sys.stdout):
        self.stub, self.out, self.n, self.q, self.last, self.params = stub, out, 0, [], None, b""

    def write(self, data):
        self.n += 1
        d = bytes(data)
        if len(d) == 31 and d[:4] == b"USBC":
            sub = d[16]
            n, addr = struct.unpack_from("<II", d, 20)
            what = {0x13: "RAM write", 0x93: "RAM read ", 0x20: "run      "}[sub]
            print("  #%-4d CBW %s addr %#010x len %#x" % (self.n, what, addr, 0 if sub == 0x20 else n),
                  file=self.out)
            self.last = (sub, addr, n)
            if sub == 0x93:
                if addr == L.RS_PARAM:
                    self.q.append(self._fake_params())
                elif L.RS_CODE_BASE <= addr < L.RS_PARAM:
                    off = addr - L.RS_CODE_BASE
                    self.q.append(self.stub[off:off + n])
                else:
                    self.q.append(bytes(n))
                self.q.append(self.CSW_OK)
            elif sub == 0x20:
                self.q.append(self.CSW_OK)
        else:
            print("  #%-4d data %d bytes" % (self.n, len(d)), file=self.out)
            if self.last and self.last[0] == 0x13 and self.last[1] == L.RS_PARAM:
                self.params = d
            self.q.append(self.CSW_OK)

    def _fake_params(self):
        p = L.unpack(self.params)
        p.update(status=0, done_seq=p["seq"], version=L.RS_VERSION, entry_lr=L.BROM_LOOP_RET,
                 api_ptr=L.PUBLIC_ROM_CARD_READ_PTR, flags=3, run_flag_seen=0xFF,
                 done_sectors=p["count"], crc32=zlib.crc32(bytes(p["count"] * L.RS_SECTOR)))
        return struct.pack("<%dI" % len(L.PARAM_FIELDS), *[p[k] for k in L.PARAM_FIELDS])

    def read(self, n, timeout_ms=5000):
        r = self.q.pop(0)
        if len(r) != n:
            raise RomStubError("plan link: %d bytes queued, %d requested" % (len(r), n))
        return r


def main():
    ap = argparse.ArgumentParser(description="ROM-only stub host session (offline planner)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pl = sub.add_parser("plan", help="print the transfers for reading a sector range (dry run)")
    pl.add_argument("--lba", type=lambda s: int(s, 0), required=True)
    pl.add_argument("--count", type=lambda s: int(s, 0), required=True)
    pl.add_argument("--stub", default=str(Path(__file__).resolve().parent / "build" / "romstub.bin"))
    a = ap.parse_args()
    stub = Path(a.stub).read_bytes()
    link = PlanLink(stub)
    r = RomStubReader(link, stub)
    print("upload:")
    r.upload()
    print("ping:")
    r.ping()
    print("read %#x sectors from lba %#x (each block twice):" % (a.count, a.lba))
    r.read_range(a.lba, a.count)
    print("leave:")
    r.leave()
    print("plan: %d transfers, all within %#x..%#x, opcodes %s only (dry run, no device)"
          % (link.n, L.RS_WINDOW[0], L.RS_WINDOW[1], ", ".join(sorted("%02x/%02x" % c for c in ALLOWED_CB))))


if __name__ == "__main__":
    main()
