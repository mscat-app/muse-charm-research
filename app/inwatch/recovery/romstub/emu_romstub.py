#!/usr/bin/env python3
"""Run the ROM-only read stub on unicorn's Cortex-M33 model INSIDE the public leopard boot ROM.

Nothing here touches a device. The boot ROM image (public brom.hex converted to brom.bin) is read
from a path given on the command line (default: derived from this file's location, see
default_brom()); it is never copied anywhere.

What runs for real (ROM machine code from brom.bin, executed instruction by instruction):
  * the ROM's CBW parser for the run command: 0xb90 (reads "USBC" + bytes 4..15 from the bulk FIFO
    0x40050088) -> 0xca8 (sub-command byte) -> 0x1174 (skips CBW bytes 17..23, takes the entry
    from bytes 24..27, stores it at 0x2ff60aac, sets 0x2ff60ab1 = 0xff) -> 0x10e4 (CSW);
  * the ROM ADFU main loop from 0x19d6: run-flag test, p_launch(5, entry, 0) = bl 0x220 = bx r1,
    and after the stub returns: 0x19f2 -> 0x19c8 watchdog feed -> 0x1814 timeout test -> 0x19d6;
  * the stub itself (build/romstub.bin), including its call through the ROM API slot [0x194].
What is faked:
  * p_brom_card_read (0x1a90): replaced by `bx lr` in the emulator's copy and served from a Python
    "eMMC" image (FakeCard). It also records PRIMASK at every call;
  * the RAM write / RAM read commands (0xCD/0x13, 0xCD/0x93): modelled in Python with the CBW
    layout the ROM uses (0xca8: len = CBW[20:24], address = CBW[24:28]); their DMA code (0x8b8) is
    not executed;
  * MMIO: a register file; bulk FIFO reads come from the queued CBW; 0x4005000f reads 0x08 so the
    CSW sender 0x10e4 finishes; the timer 0x4000c108 counts down.

usage: emu_romstub.py [--brom PATH] [--stub PATH]      (self-check, prints PASS/FAIL lines)
"""
import argparse
import random
import struct
import sys
import zlib
from pathlib import Path

from unicorn import Uc, UC_ARCH_ARM, UC_MODE_THUMB, UC_MODE_MCLASS, UC_HOOK_CODE
from unicorn.arm_const import (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R4,
                               UC_ARM_REG_R5, UC_ARM_REG_R6, UC_ARM_REG_R7, UC_ARM_REG_R8,
                               UC_ARM_REG_R9, UC_ARM_REG_R10, UC_ARM_REG_R11, UC_ARM_REG_SP,
                               UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_PRIMASK, UC_CPU_ARM_CORTEX_M33)

sys.path.insert(0, str(Path(__file__).resolve().parent))
import layout as L  # noqa: E402

HERE = Path(__file__).resolve().parent

# ---- public leopard BROM addresses (evidence: static2/rom_stub.md) ----
ROM_CBW_PARSE = 0x0B90       # bulk-out handler: CBW signature + bytes 4..15
ROM_LOOP_TEST = 0x19D6       # ldrb r0,[r5,#9] ; cmp #0xff
ROM_LOOP_FEED = 0x19C8       # bl 0x3280 (WD_CTL = 0x1d)
ROM_LOOP_RET = 0x19F2        # instruction after bl 0x220
ROM_CARD_READ = 0x1A90       # p_brom_card_read (API slot 0x194 holds 0x1a91)
ROM_STATE = 0x2FF60AA8       # ADFU state block; +0 session/packet size, +4 entry, +9 run flag
ROM_GLOBALS = 0x2FF60000
RAM_BASE, RAM_SIZE = 0x2FF60000, 0x60000      # 0x2ff60000..0x2ffc0000 (BROM 0x1f8-0x202 range check)
MMIO_BASE, MMIO_SIZE = 0x40000000, 0x100000
SENTINEL = 0x0000F000        # inside the mapped ROM page, never executed by the ROM paths used
MBREC_SP = 0x2FF67E00        # below mbrec's initial SP 0x2ff67ff0 (ADFU entered via mbrec)
FIFO_OUT = 0x40050088        # bulk OUT FIFO (CBW bytes)
FIFO_IN = 0x40050084         # bulk IN FIFO (CSW, read data)
EP_STAT = 0x4005000F


def default_brom():
    # muse-app/inwatch/recovery/romstub -> project root is four levels up
    return HERE.parents[3] / "research_private" / "recovery_2026-12-11" / "adfu" / "brom.bin"


def default_stub():
    return HERE / "build" / "romstub.bin"


class FakeCard:
    """A deterministic fake eMMC: every sector starts with its LBA, the rest is pseudo-random."""

    def __init__(self, sectors=0x4000, seed=1, fail_lba=None, fail_ret=1, silent_lba=None):
        rnd = random.Random(seed)
        self.sectors = sectors
        self.data = bytearray(rnd.getrandbits(8) for _ in range(sectors * 512))
        for lba in range(sectors):
            struct.pack_into("<I", self.data, lba * 512, lba)
        self.fail_lba, self.fail_ret = fail_lba, fail_ret
        self.silent_lba = silent_lba      # a call covering it reports OK but writes nothing (b"")
        self.calls = []

    def read(self, lba, count):
        if self.fail_lba is not None and lba <= self.fail_lba < lba + count:
            return None
        if self.silent_lba is not None and lba <= self.silent_lba < lba + count:
            return b""
        if lba + count > self.sectors:
            return None
        return bytes(self.data[lba * 512:(lba + count) * 512])


class RomEmu:
    def __init__(self, brom_path, stub_path=None, card=None, session_active=True):
        self.brom = Path(brom_path).read_bytes()
        if struct.unpack_from("<I", self.brom, L.BROM_API_CARD_READ)[0] != ROM_CARD_READ | 1:
            raise SystemExit("brom image: API slot 0x194 is not 0x1a91 (wrong file?)")
        self.card = card or FakeCard()
        uc = self.uc = Uc(UC_ARCH_ARM, UC_MODE_THUMB | UC_MODE_MCLASS)
        uc.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M33)
        rom = bytearray(self.brom.ljust(0x10000, b"\xff"))
        rom[ROM_CARD_READ:ROM_CARD_READ + 2] = b"\x70\x47"     # bx lr (emulator copy only)
        uc.mem_map(0, 0x10000)
        uc.mem_write(0, bytes(rom))
        uc.mem_map(RAM_BASE, RAM_SIZE)
        uc.mmio_map(MMIO_BASE, MMIO_SIZE, self._mmio_read, None, self._mmio_write, None)
        self.regs = {}
        self.fifo = bytearray()
        self.csw = bytearray()
        self.timer = 0xFFFFFFFF
        self.mmio_writes = []
        self.in_stub = False
        self.launches = 0
        self.returns = 0
        self.entry_regs = []
        self.return_regs = []
        self.card_calls = []
        self.post_return_tests = 0
        self.reset_seen = False
        self.max_launches = 1
        self.stop_after_return = True
        self.sp = MBREC_SP
        # ROM state as after 0x3900 (USB init) and enumeration
        self.w32(ROM_STATE + 8, 0x55)          # [0x2ff60ab0]=0x55, run flag byte 0x2ff60ab1 = 0
        self.w32(ROM_STATE, 0x40 if session_active else 0)    # set by SET_CONFIGURATION at ROM 0x5a90
        uc.hook_add(UC_HOOK_CODE, self._h_card_read, begin=ROM_CARD_READ, end=ROM_CARD_READ)
        uc.hook_add(UC_HOOK_CODE, self._h_entry, begin=L.RS_CODE_BASE, end=L.RS_CODE_BASE)
        uc.hook_add(UC_HOOK_CODE, self._h_ret, begin=ROM_LOOP_RET, end=ROM_LOOP_RET)
        uc.hook_add(UC_HOOK_CODE, self._h_test, begin=ROM_LOOP_TEST, end=ROM_LOOP_TEST)
        if stub_path is not None:
            self.load_stub(Path(stub_path).read_bytes())

    # ---- memory helpers (the "host" side uses these only through FakeRomDevice) ----
    def w32(self, a, v):
        self.uc.mem_write(a, struct.pack("<I", v & 0xFFFFFFFF))

    def r32(self, a):
        return struct.unpack("<I", self.uc.mem_read(a, 4))[0]

    def r8(self, a):
        return self.uc.mem_read(a, 1)[0]

    def load_stub(self, blob):
        if len(blob) > L.RS_CODE_MAX:
            raise ValueError("stub too large")
        self.uc.mem_write(L.RS_CODE_BASE, blob)

    # ---- MMIO model ----
    def _mmio_read(self, uc, off, size, _):
        a = MMIO_BASE + off
        if a == FIFO_OUT:
            v = int.from_bytes(self.fifo[:size].ljust(size, b"\0"), "little")
            del self.fifo[:size]
            return v
        if a == EP_STAT:
            return 0x08
        if a == 0x4000C108:
            self.timer = (self.timer - 240) & 0xFFFFFFFF     # 10 us per read at 24 ticks/us
            return self.timer
        return self.regs.get(a, 0)

    def _mmio_write(self, uc, off, size, value, _):
        a = MMIO_BASE + off
        self.regs[a] = value
        self.mmio_writes.append((self.in_stub, a, size, value))
        if a == FIFO_IN:
            self.csw += int(value).to_bytes(size, "little")
        if a == L.WD_CTL and value == L.WD_CTL_RESET:
            self.reset_seen = True
            uc.emu_stop()

    # ---- hooks ----
    def _regs(self):
        R = self.uc.reg_read
        return dict(r4=R(UC_ARM_REG_R4), r5=R(UC_ARM_REG_R5), r6=R(UC_ARM_REG_R6), r7=R(UC_ARM_REG_R7),
                    r8=R(UC_ARM_REG_R8), r9=R(UC_ARM_REG_R9), r10=R(UC_ARM_REG_R10),
                    r11=R(UC_ARM_REG_R11), sp=R(UC_ARM_REG_SP), lr=R(UC_ARM_REG_LR),
                    r0=R(UC_ARM_REG_R0), r1=R(UC_ARM_REG_R1), r2=R(UC_ARM_REG_R2),
                    primask=R(UC_ARM_REG_PRIMASK))

    def _h_entry(self, uc, addr, size, _):
        self.launches += 1
        self.in_stub = True
        self.entry_regs.append(self._regs())
        if self.launches > self.max_launches:
            uc.emu_stop()

    def _h_ret(self, uc, addr, size, _):
        self.returns += 1
        self.in_stub = False
        self.return_regs.append(self._regs())

    def _h_test(self, uc, addr, size, _):
        if self.returns >= 1:
            self.post_return_tests += 1
            if self.stop_after_return and self.post_return_tests >= 2:
                uc.emu_stop()                   # one full loop pass after the return: no relaunch

    def _h_card_read(self, uc, addr, size, _):
        R = uc.reg_read
        lba, count, buf = R(UC_ARM_REG_R0), R(UC_ARM_REG_R1), R(UC_ARM_REG_R2)
        call = dict(lba=lba, count=count, buf=buf, primask=R(UC_ARM_REG_PRIMASK), lr=R(UC_ARM_REG_LR))
        self.card_calls.append(call)
        ok_buf = (buf % 4 == 0 and L.RS_BUF <= buf and buf + count * 512 <= L.RS_BUF + L.RS_BUF_SIZE
                  and count >= 1)
        data = self.card.read(lba, count) if ok_buf else None
        if data is None:
            call["ret"] = self.card.fail_ret if ok_buf else 0xBAD
            uc.reg_write(UC_ARM_REG_R0, call["ret"])
            return
        if data:                            # b"": a silent card that reports OK and writes nothing
            uc.mem_write(buf, data)
        call["ret"] = 0
        uc.reg_write(UC_ARM_REG_R0, 0)      # then the patched `bx lr` returns to the caller

    # ---- ROM paths ----
    def rom_run_cbw(self, cbw):
        """Feed a run CBW through the ROM's own parser 0xb90 -> 0xca8 -> 0x1174 -> CSW 0x10e4."""
        if len(cbw) != 31:
            raise ValueError("CBW must be 31 bytes")
        self.fifo = bytearray(cbw)
        self.csw = bytearray()
        uc = self.uc
        uc.reg_write(UC_ARM_REG_SP, self.sp - 0x100)    # IRQ frame below the thread stack
        uc.reg_write(UC_ARM_REG_LR, SENTINEL | 1)
        uc.emu_start(ROM_CBW_PARSE | 1, SENTINEL, count=200000)
        if uc.reg_read(UC_ARM_REG_PC) != SENTINEL:
            raise RuntimeError("ROM CBW handler did not return (pc=%#x)" % uc.reg_read(UC_ARM_REG_PC))
        leftover = bytes(self.fifo)
        self.fifo = bytearray()
        return bytes(self.csw), leftover

    def rom_main_loop(self, max_insns=20_000_000, max_launches=1, stop_after_return=True):
        """Run the ROM ADFU loop from 0x19d6 as p_adfu_launcher leaves it (r4 start, r5, r6)."""
        uc = self.uc
        self.max_launches = max_launches
        self.stop_after_return = stop_after_return
        self.returns = 0
        self.post_return_tests = 0
        self.launches = 0
        self.entry_regs, self.return_regs = [], []
        callee = dict(r4=self.timer // 24, r5=ROM_STATE, r6=ROM_GLOBALS, r7=0x77777777, r8=0x88888888,
                      r9=0x99999999, r10=0xAAAAAAAA, r11=0xBBBBBBBB)
        for name, reg in (("r4", UC_ARM_REG_R4), ("r5", UC_ARM_REG_R5), ("r6", UC_ARM_REG_R6),
                          ("r7", UC_ARM_REG_R7), ("r8", UC_ARM_REG_R8), ("r9", UC_ARM_REG_R9),
                          ("r10", UC_ARM_REG_R10), ("r11", UC_ARM_REG_R11)):
            uc.reg_write(reg, callee[name])
        uc.reg_write(UC_ARM_REG_SP, self.sp)
        uc.reg_write(UC_ARM_REG_PRIMASK, 0)
        uc.emu_start(ROM_LOOP_TEST | 1, SENTINEL, count=max_insns)
        return dict(callee=callee, pc=uc.reg_read(UC_ARM_REG_PC), sp_end=uc.reg_read(UC_ARM_REG_SP),
                    primask_end=uc.reg_read(UC_ARM_REG_PRIMASK))


# ---------------------------------------------------------------- fake ROM USB device for the host
class FakeRomDevice:
    """Bulk-endpoint Link (write/read) for host_session.RomStubReader, backed by RomEmu."""

    PUBLIC_INQUIRY = b"\x00CADFUD(QA\x00"      # what the ROM of the unit answered (G3); 0xCC is modelled

    def __init__(self, emu, inquiry=PUBLIC_INQUIRY):
        self.emu = emu
        self.inquiry = inquiry
        self.out = bytearray()
        self.pending_write = None
        self.cbws = []

    @staticmethod
    def _csw(status=0):
        return b"USBS" + struct.pack("<IIB", 0, 0, status)     # ROM CSW: tag 0 (0x10e4)

    def write(self, data):
        data = bytes(data)
        if self.pending_write is not None:
            addr, n = self.pending_write
            if len(data) != n:
                raise IOError("RAM write data phase length mismatch")
            self.emu.uc.mem_write(addr, data)
            self.pending_write = None
            self.out += self._csw()
            return
        if len(data) != 31 or data[:4] != b"USBC":
            raise IOError("not a CBW")
        self.cbws.append(data)
        if data[15] == 0xCC:
            n = struct.unpack_from("<H", data, 22)[0]
            self.out += self.inquiry[:n].ljust(n, b"\0") + self._csw()
            return
        if data[15] != 0xCD:
            raise IOError("FakeRomDevice: opcode 0x%02x not modelled" % data[15])
        sub = data[16]
        n, addr = struct.unpack_from("<II", data, 20)
        if sub & 0x7F == 0x13:
            if sub & 0x80:
                self.out += bytes(self.emu.uc.mem_read(addr, n)) + self._csw()
            else:
                self.pending_write = (addr, n)
        elif sub == 0x20:
            csw, _ = self.emu.rom_run_cbw(data)    # real ROM code: parse, store entry, CSW
            self.out += csw
            self.emu.rom_main_loop()               # real ROM loop + stub (USB IRQ masked meanwhile)
        else:
            raise IOError("FakeRomDevice: sub-command 0x%02x not modelled" % sub)

    def read(self, n, timeout_ms=5000):
        if len(self.out) < n:
            raise IOError("FakeRomDevice: host wants %d bytes, %d queued" % (n, len(self.out)))
        r = bytes(self.out[:n])
        del self.out[:n]
        return r


# ---------------------------------------------------------------- self-check
def run_cbw(entry):
    cb = bytearray(16)
    cb[0], cb[1] = 0xCD, 0x20
    struct.pack_into("<I", cb, 9, entry)
    return b"USBC" + struct.pack("<IIBBB", 7, 0, 0, 0, 16) + bytes(cb)


def selfcheck(brom, stub):
    results = []

    def check(name, cond, detail=""):
        results.append((name, bool(cond)))
        print("%s  %s%s" % ("PASS" if cond else "FAIL", name, ("  [" + detail + "]") if detail else ""))

    def fresh(card=None, **kw):
        return RomEmu(brom, stub, card=card, **kw)

    def go(emu, op, lba=0, count=0, chunk=0, seq=1):
        emu.uc.mem_write(L.RS_PARAM, L.pack_request(op, lba, count, chunk, seq))
        csw, left = emu.rom_run_cbw(run_cbw(L.RS_ENTRY))
        info = emu.rom_main_loop()
        return csw, left, info, L.unpack(bytes(emu.uc.mem_read(L.RS_PARAM, L.RS_PARAM_SIZE)))

    # 1. READ through the real ROM run handler and loop
    emu = fresh()
    csw, left, info, p = go(emu, L.RS_OP_READ, lba=0x80, count=64, chunk=16, seq=5)
    check("run CBW parsed by ROM 0xb90/0xca8/0x1174: entry stored at 0x2ff60aac",
          emu.r32(ROM_STATE + 4) == L.RS_ENTRY, "%#x" % emu.r32(ROM_STATE + 4))
    check("ROM CSW from 0x10e4 is 'USBS' tag 0 status 0", csw == b"USBS" + bytes(9), csw.hex())
    check("ROM consumed exactly CBW bytes 0..27", len(left) == 3)
    check("stub launched exactly once", emu.launches == 1, str(emu.launches))
    e = emu.entry_regs[0] if emu.entry_regs else {}
    check("launch = p_launch(5, entry, 0): r0=5 r1=entry r2=0, LR=0x19f3",
          e.get("r0") == 5 and e.get("r1") == L.RS_ENTRY and e.get("r2") == 0 and e.get("lr") == L.BROM_LOOP_RET,
          "r0=%s r1=%s lr=%s" % (e.get("r0"), hex(e.get("r1", 0)), hex(e.get("lr", 0))))
    check("control returned to the ROM loop at 0x19f2", emu.returns == 1)
    rr = emu.return_regs[0] if emu.return_regs else {}
    check("r4-r11 and SP preserved across the stub",
          all(rr.get(k) == info["callee"][k] for k in info["callee"]) and rr.get("sp") == MBREC_SP)
    check("ROM loop went on: flag test at 0x19d6 passed twice after return, no relaunch",
          emu.post_return_tests >= 2 and emu.launches == 1)
    check("run flag 0x2ff60ab1 cleared (!= 0xff)", emu.r8(L.BROM_RUN_FLAG) != 0xFF, hex(emu.r8(L.BROM_RUN_FLAG)))
    check("result: status OK, done_seq = seq, 64 sectors, 4 calls of 16",
          p["status"] == L.RS_ST_OK and p["done_seq"] == 5 and p["done_sectors"] == 64 and p["calls"] == 4,
          str({k: p[k] for k in ("status", "done_seq", "done_sectors", "calls")}))
    check("card_read calls: (0x80,16) (0x90,16) (0xa0,16) (0xb0,16) into RS_BUF, PRIMASK=1",
          [(c["lba"], c["count"], c["buf"] - L.RS_BUF, c["primask"]) for c in emu.card_calls]
          == [(0x80 + 16 * i, 16, 16 * i * 512, 1) for i in range(4)])
    buf = bytes(emu.uc.mem_read(L.RS_BUF, 64 * 512))
    check("buffer == fake eMMC sectors 0x80..0xbf", buf == emu.card.read(0x80, 64))
    tail = bytes(emu.uc.mem_read(L.RS_BUF + 64 * 512, 512))
    check("READ poisons only count*512 bytes of the buffer", tail != L.poison_sector(5))
    check("device CRC-32 == zlib.crc32(buffer)", p["crc32"] == zlib.crc32(buf), "%#x" % p["crc32"])
    check("entry_lr / api_ptr / flags reported", p["entry_lr"] == L.BROM_LOOP_RET
          and p["api_ptr"] == L.PUBLIC_ROM_CARD_READ_PTR and p["flags"] == (L.RS_F_ROM_MATCH | L.RS_F_FLAG_CLEAR)
          and p["run_flag_seen"] == 0xFF)
    stub_w = [(a, v) for s, a, _, v in emu.mmio_writes if s]
    check("stub wrote no MMIO except WD_CTL feed 0x1d", stub_w and all(a == L.WD_CTL and v == L.WD_CTL_FEED
                                                                       for a, v in stub_w), str(len(stub_w)))
    check("PRIMASK restored to 0 when back in the ROM loop", info["primask_end"] == 0)

    # 2. second run in the same session (ROM state reused), max buffer, default chunk
    csw, left, info, p = go(emu, L.RS_OP_READ, lba=0x3000, count=L.RS_MAX_SECTORS, chunk=0, seq=6)
    buf = bytes(emu.uc.mem_read(L.RS_BUF, L.RS_MAX_SECTORS * 512))
    check("second run: 80 sectors, default chunk 16 -> 5 calls, data and CRC match",
          p["status"] == L.RS_ST_OK and p["calls"] == 5 and buf == emu.card.read(0x3000, 80)
          and p["crc32"] == zlib.crc32(buf) and emu.launches == 1 and emu.returns == 1)

    # 2b. small read with default chunk: chunk clamps to count
    csw, left, info, p = go(emu, L.RS_OP_READ, lba=0x7, count=8, chunk=0, seq=7)
    check("count 8 with default chunk -> one card_read of 8 sectors",
          p["status"] == L.RS_ST_OK and p["calls"] == 1 and emu.card_calls[-1]["count"] == 8
          and bytes(emu.uc.mem_read(L.RS_BUF, 8 * 512)) == emu.card.read(7, 8))

    # 2c. a card that reports OK but writes nothing leaves the per-run poison (stale-buffer witness)
    emu = fresh(FakeCard(silent_lba=0x84))
    _, _, _, p = go(emu, L.RS_OP_READ, lba=0x80, count=8, chunk=4, seq=0x21)
    buf = bytes(emu.uc.mem_read(L.RS_BUF, 8 * 512))
    check("silent card: sectors 0x84..0x87 keep RS_POISON ^ seq, 0x80..0x83 hold card data, CRC covers both",
          p["status"] == L.RS_ST_OK and buf[:4 * 512] == emu.card.read(0x80, 4)
          and all(buf[i * 512:(i + 1) * 512] == L.poison_sector(0x21) for i in range(4, 8))
          and p["crc32"] == zlib.crc32(buf))
    _, _, _, p = go(emu, L.RS_OP_READ, lba=0x80, count=8, chunk=4, seq=0x22)
    buf2 = bytes(emu.uc.mem_read(L.RS_BUF, 8 * 512))
    check("silent card: a second run with another seq differs (double read cannot agree on stale bytes)",
          buf2[4 * 512:] != buf[4 * 512:] and buf2[4 * 512:5 * 512] == L.poison_sector(0x22))

    # 3. card error -> reported, still returns cleanly
    emu = fresh(FakeCard(fail_lba=0x105))
    _, _, _, p = go(emu, L.RS_OP_READ, lba=0x100, count=32, chunk=4, seq=9)
    check("card error: status CARD_ERR, fail_lba 0x104, ret 1, 1 good call, returned once",
          p["status"] == L.RS_ST_CARD_ERR and p["fail_lba"] == 0x104 and p["card_ret"] == 1
          and p["done_sectors"] == 4 and emu.returns == 1 and emu.launches == 1 and p["done_seq"] == 9)

    # 4. argument / magic / op checks: no card access
    for name, req, want in (("count 0", (L.RS_OP_READ, 0, 0, 0), L.RS_ST_BAD_ARGS),
                            ("count 81", (L.RS_OP_READ, 0, 81, 0), L.RS_ST_BAD_ARGS),
                            ("chunk > count", (L.RS_OP_READ, 0, 4, 8), L.RS_ST_BAD_ARGS),
                            ("lba wrap", (L.RS_OP_READ, 0xFFFFFFF0, 32, 0), L.RS_ST_BAD_ARGS),
                            ("unknown op", (7, 0, 1, 0), L.RS_ST_BAD_OP),
                            ("ping", (L.RS_OP_PING, 0, 0, 0), L.RS_ST_OK)):
        emu = fresh()
        _, _, _, p = go(emu, *req, seq=3)
        check("%s -> status %d, no card_read, returned once" % (name, want),
              p["status"] == want and not emu.card_calls and emu.returns == 1 and emu.launches == 1)
    emu = fresh()
    emu.uc.mem_write(L.RS_PARAM, L.pack_request(L.RS_OP_READ, 0, 1, 0, 4, magic=0x12345678))
    emu.rom_run_cbw(run_cbw(L.RS_ENTRY))
    emu.rom_main_loop()
    p = L.unpack(bytes(emu.uc.mem_read(L.RS_PARAM, L.RS_PARAM_SIZE)))
    check("bad magic -> BAD_MAGIC, no card_read", p["status"] == L.RS_ST_BAD_MAGIC and not emu.card_calls)

    # 5. RESET op: WD_CTL = 0x5f, never returns
    emu = fresh()
    emu.uc.mem_write(L.RS_PARAM, L.pack_request(L.RS_OP_RESET, seq=11))
    emu.rom_run_cbw(run_cbw(L.RS_ENTRY))
    emu.rom_main_loop(max_insns=200000)
    check("reset op: WD_CTL=0x5f written from the stub, no return, no card_read",
          emu.reset_seen and emu.returns == 0 and not emu.card_calls)

    # 6. negative control: a stub that returns WITHOUT clearing 0x2ff60ab1 is relaunched by the ROM
    emu = fresh()
    emu.load_stub(b"\x70\x47")                  # bx lr
    emu.rom_run_cbw(run_cbw(L.RS_ENTRY))
    emu.rom_main_loop(max_insns=200000, max_launches=3, stop_after_return=False)
    check("control: plain `bx lr` stub is relaunched by the ROM (flag condition is real)",
          emu.launches > 3, str(emu.launches))

    ok = all(c for _, c in results)
    print("emu_romstub: %d/%d checks passed" % (sum(c for _, c in results), len(results)))
    return ok


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--brom", default=str(default_brom()), help="public leopard brom.bin (converted brom.hex)")
    ap.add_argument("--stub", default=str(default_stub()), help="build/romstub.bin")
    a = ap.parse_args()
    sys.exit(0 if selfcheck(a.brom, a.stub) else 1)


if __name__ == "__main__":
    main()
