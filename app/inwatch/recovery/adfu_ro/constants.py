"""Fixed facts the tool relies on. Sources: recovery PLAN section 0 and private notes.

Nothing here is vendor binary data: only addresses, sizes, hashes and the partition table layout.
"""

# ---------------------------------------------------------------- USB identity
VID = 0x10D6
PID_ROM_ADFU = 0x10D6            # boot ROM download mode (public BROM 0x5d04). The ONLY accepted device.
EP_OUT = 0x02                    # as used by actions-adfu for both stages (loader rx 0x40050010/FIFO 0x88, tx
EP_IN = 0x81                     # 0x4005000c/FIFO 0x84; mapping INFERRED, private notes section 12)

# ---------------------------------------------------------------- loader
LEOPARD_LOADER_SHA256 = "c17c6f67cd5b6a86ed2e5e96dbebe60384d185aa77e6447ddc47339a467580c5"

# In-memory patch of the leopard loader for DT's eMMC wiring (private notes, 2026-12-12).
# The card init 0x2ff72c40 only tries pin groups 0..2 (gpio8-13 / 18-25 / 57-63); DT's eMMC is on SD0 at
# GPIO0-3,6,7 = the loader's own group 3 (0x2ff727a4: GPIO1 0x300a CLK, GPIO0/2/3/6/7 0x180a), never reached.
# Patch: try group 3 only (r4 = 3, loop ends at 4) and leave GPIO64 alone (two calls NOPed; the SDK board
# uses it as active-low card power, its role on DT's PCB is unknown). The file on disk is never changed.
LOADER_PATCHES = {
    "dt-emmc": {
        "edits": (                                  # (file offset, original bytes, new bytes)
            (0x2C48, "00f062fa", "00bf00bf"),       # bl 0x2ff73110 (GPIO64 output enable) -> nop; nop
            (0x2C5C, "00f066fa", "00bf00bf"),       # bl 0x2ff7312c (GPIO64 level)         -> nop; nop
            (0x2C60, "0024", "0324"),               # movs r4,#0 -> movs r4,#3   (first group = 3)
            (0x2CD8, "032c", "042c"),               # cmp r4,#3  -> cmp r4,#4    (last group = 3)
        ),
        "sha256": "6d1b5ed31cba172b1dca197c4eabebe26e90ab5681024a8b03d9347631279882",
    },
}
LEOPARD_LOADER_SIZE = 57188
LOADER_LOAD_ADDR = 0x2FF70000
LOADER_ENTRY = 0x2FF70001        # Thumb entry, as in fw_product.cfg / actions-adfu
LOADER_SP = 0x2FF6FFF0           # literal at file offset 0x240 (ldr r0,[pc,#0x23c]; mov sp,r0)
LOADER_VTOR = 0x2FF70100         # literal at file offset 0x248, stored to 0xe000ed08
LOADER_SP_LITERAL_OFF = 0x240
LOADER_SCB_VTOR_LITERAL_OFF = 0x244
LOADER_VTOR_LITERAL_OFF = 0x248
SCB_VTOR = 0xE000ED08
# RAM window the ROM RAM-write / RAM-read opcodes may touch (loader image only, rounded up).
LOADER_RAM_WINDOW = (LOADER_LOAD_ADDR, LOADER_LOAD_ADDR + 0x10000)

# Known wrong loaders (lark memory map: SP 0x01007ff0, VTOR 0x01010100). Refused by name.
KNOWN_BAD_LOADERS = {
    "c2b5a010d5c661996ccd80c90690ea544de3b736f03dd143000c8f1eb6961f6e": "lark adfus_u.bin (13,896 B)",
    "0aefabef3c09374b170d9a784bc5983ab6a1c904e945556de27e1fcb31b8847d": "lark SDK adfus_u.bin (48,792 B)",
    "ee57bd899a2b2623d9e9d3b5d8fa7c970ada8df717e69c122c8ce19be3d6f8d8": "lark SDK adfus.bin (UART loader)",
}
LARK_SP = 0x01007FF0

# ---------------------------------------------------------------- ROM-only stub path (step G4R, ../romstub)
# Mirrors ../romstub/layout.py (checked by tests/test_romread.py). The ROM's own p_brom_card_read is called by a
# 636-byte stub in SRAM; no loader is uploaded on this path, so no loader command exists in that session.
ROM_INQUIRY_EXPECTED = b"\x00CADFUD(QA\x00"   # what this unit's ROM answered in G3/G4 (PROVEN)
ROMSTUB_SHA256 = "7bda19a8379f00c656d9ce667f5b46e515b76d404d0b5b8f3447f1ebdb5e55df"   # romstub 1.1 build
ROMSTUB_BASE = 0x2FF72000
ROMSTUB_CODE_MAX = 0x800
ROMSTUB_ENTRY = ROMSTUB_BASE | 1
ROMSTUB_PARAM = 0x2FF72800
ROMSTUB_PARAM_SIZE = 0x48
ROMSTUB_BUF = 0x2FF73000
ROMSTUB_BUF_SIZE = 0xA000
# The only RAM a G4R session may touch: writes go to the stub code and parameter block only, reads may also
# fetch the sector buffer. Run only at ROMSTUB_ENTRY.
ROMSTUB_WRITE_WINDOW = (ROMSTUB_BASE, ROMSTUB_PARAM + ROMSTUB_PARAM_SIZE)
ROMSTUB_READ_WINDOWS = (ROMSTUB_WRITE_WINDOW, (ROMSTUB_BUF, ROMSTUB_BUF + ROMSTUB_BUF_SIZE))
ROMSTUB_MAGIC = 0x42545352
ROMSTUB_OP_READ, ROMSTUB_OP_RESET, ROMSTUB_OP_PING = 1, 2, 3
ROMSTUB_MAX_SECTORS = ROMSTUB_BUF_SIZE // 512
ROMSTUB_STATUS_RUNNING = 0xFFFFFFFF

# ---------------------------------------------------------------- ROM / loader protocol
ROM_CHUNK = 4096                 # actions-adfu: 32 KB transfers stalled on macOS
LOADER_STATUS_OK = 0x000000AA    # 4 bytes AA 00 00 00 (loader 0x2ff74a64)
LOADER_STATUS_SHORT_RECEIVE = 0x030000AA   # AA 00 00 03: write data phase cut short, chunk not written
LOADER_CHANNEL = 8
RS_MAX = 0x4000                  # loader rs chunk (0x2ff74efc); one driver read per rs command
SECTOR = 512                     # card read uses addr>>9 (0x2ff72e2e)
STORAGE_SUB_CARD = 1             # `is` sub=1 -> card/eMMC (0x2ff724dc -> 0x2ff73060)
AF_SUB_REBOOT = 1                # `af` sub=1 -> WD_CTL=0x5f (0x2ff73238)
U32_LIMIT = 1 << 32

# ---------------------------------------------------------------- dump defaults
BLOCK = RS_MAX
DEFAULT_START = 0x0
DEFAULT_LENGTH = 0x480000        # every non-resource partition (PLAN 0.1)
G4_START = 0x10000               # fw0_para (ACPT table), compared with param_raw.bin
G4_LENGTH = 0x8000               # 64 sectors = fw0_para only (fw1_para mirror is 0x18000..0x20000)
FAT_WINDOW_START = 0xD500000     # end of runtimelog; reads beyond need a separate decision
# Decoy reads used to make stale-buffer errors visible (read-only, inside fw0_boot / fw0_sys).
DEFAULT_DECOY_SEEDS = (0x8000, 0xD4000, 0x100000, 0x180000, 0x200000, 0x280000, 0x300000)

# ---------------------------------------------------------------- step G6: write-path canary (canary.py)
# Static basis: private_notes ONE fixed block in the middle of
# runtimelog (0xd400000+0x100000, a runtime log area, last partition before the FAT window). The canary reads it
# (witnessed), saves it, writes the SAME bytes back to the SAME address and verifies by witnessed read-back.
G6_TARGET = (0xD480000, 0x4000)              # (byte address, length): the only write a G6 session may send
G6_TARGETS = (G6_TARGET,)                    # allow-list; nothing else is accepted by the guard
G6_READ_SCOPE = (0x0, FAT_WINDOW_START)      # every rs of a G6 session (target, decoys, probes)
G6_WRITE_XFER = 64                           # data phase in 64-byte bulk OUT transfers: the loader's receive
                                             # takes at most 64 bytes per packet (0x2ff7475a), like its 64-byte IN
G6_MAX_REWRITES = 2                          # rewrites of the original bytes after a verified mismatch
G6_SETTLE_S = 1.0                            # wait after a write status before the next command (no CMD13 busy
                                             # poll after CMD12 in the driver, 0x2ff72f18)
G6_WRITE_STATUS_TIMEOUT_MS = 15000           # driver worst case: DMA 1 s + transfer 1 s + CMD12 5 s
LOADER_DISPATCH_TABLE_OFF = 0xC44            # 16 two-letter command codes in the loader (0x2ff70c44)

# ---------------------------------------------------------------- steps G8a / G8 (2026-12-12, canary.py + restore.py)
# Basis: private_notes The loader receives a write's data
# in 4 KiB sub-chunks with a CUMULATIVE idle budget per sub-chunk (about 0.2-0.5 s, timer rate inferred); when it
# runs out the loader sends status 3 and parses the host's later bytes as commands.
LOADER_RX_SUBCHUNK = 0x1000                  # usb_recv sub-chunk (ctx[0xc] = 0x1000, 0x2ff7c3b8)
# G8a: measure that budget on the G6 canary block with the G6b proof pattern (no command codes). The host stops
# sending part-way through the first 0x4000 chunk and times the status 3; a short receive writes nothing.
G8A_STOP_POINTS = (64, LOADER_RX_SUBCHUNK + 64, 2 * LOADER_RX_SUBCHUNK + 64)
G8A_REPEATS = 2
G8A_MAX_WAIT_S = 30.0                        # no status 3 within this: the loader waits indefinitely
# G8: write fw0_sys back from the backup, one 0x4000 block per write, pinned to the backup's bytes.
G8_REGION = (0xD2000, 0x2EE000)              # fw0_sys (DT_PARTITIONS)
G8_BLOCK = 0x4000
G8_TARGETS = tuple((a, min(G8_BLOCK, G8_REGION[0] + G8_REGION[1] - a))
                   for a in range(G8_REGION[0], G8_REGION[0] + G8_REGION[1], G8_BLOCK))
G8_SOURCE_SHA256 = "d6688c3c2b7938ba8e5b623c6243848666a256d23a9772d836a9629724844110"   # fw0_sys of the G5 dump
                                             # (= stock 1.77.1 app.bin padded with 0xFF; checked in G5)
G8_IDLE_BUDGET_MS = 533.0                    # G8a on the real watch (2026-12-12): status 3 after 533.2..533.6 ms
                                             # idle in all 6 trials (stops at +64 / +0x1040 / +0x2040); the host's
                                             # normal gap was <= 0.025 ms, idle per 4 KiB piece <= 0.101 ms
G8_PACER_FRACTION = 0.25                     # host limits = this fraction of the measured budget
G8_XFER_TIMEOUT_MS = 1000                    # one 64-byte transfer taking longer is treated as a stall
G8_MAX_REWRITES = 2
# ---------------------------------------------------------------- step G10 (patchwrite.py)
# The patched fw0_sys image (fwpatch app.bin bf90e009..., padded with 0xFF to G8_REGION[1]). It differs from the
# backup (G8_SOURCE_SHA256) in exactly these blocks, listed in APPLY order: the appended blob (unreachable on its
# own), the version string, the ACTH header sums, and last the system.test require pointer (the only thing that
# makes the blob reachable). REVERT uses the reverse order.
G10_IMAGE_SHA256 = "60fe8e5a4cfada71ee6d70ff69e17f25f5dfee86458848fd92cc69bed63df416"
G10_BLOCKS = (0x3AE000, 0x3B2000, 0x34E000, 0xD2000, 0x33E000)

# ---------------------------------------------------------------- verification
ACPT_OFFSET = 0x10000
ACPT_MIRROR_OFFSET = 0x18000
FVER_OFFSET = 0x2E8              # FVER record after the ACPT table in fw0_para (relative to 0x10000)
FVER_CRC_OFFSET = 0x364          # zlib.crc32(para[0x2e8:0x364]) stored here
ACPT_EXPECTED_CRC = 0x6250FCAA   # zlib.crc32(tbl[0:0x2E4]) of this unit (param_raw.bin)
ACPT_ENTRY_SIZE = 24

# DT partition table as decoded from param_raw.bin (PLAN 0.1). Used to synthesise fixtures and as the
# fallback layout when the dumped ACPT table is invalid. Fields:
# (name8, type, file_id, mirror_id, storage_id, flag, offset, size, file_offset)
DT_PARTITIONS = (
    ("fw0_boot", 1, 1, 0, 1, 0, 0x00008000, 0x00008000, 0x00008000),
    ("fw0_para", 6, 2, 0, 1, 0, 0x00010000, 0x00008000, 0x00010000),
    ("fw1_para", 6, 2, 1, 1, 0, 0x00018000, 0x00008000, 0x00018000),
    ("fw1_boot", 1, 1, 1, 1, 0, 0x00020000, 0x00008000, 0x00020000),
    ("fw0_rec", 3, 3, 0, 1, 0, 0x00028000, 0x00078000, 0x00028000),
    ("logbuf", 4, 251, 0, 1, 0, 0x000A0000, 0x00020000, 0x000A0000),
    ("evtbuf", 4, 252, 0, 1, 0, 0x000C0000, 0x00002000, 0x000C0000),
    ("coredump", 4, 253, 0, 1, 0, 0x000C2000, 0x00010000, 0x000C2000),
    ("fw0_sys", 2, 4, 0, 1, 0, 0x000D2000, 0x002EE000, 0x000D2000),
    ("fw0_sdfs", 4, 5, 0, 1, 0, 0x003C0000, 0x00010000, 0x003C0000),
    ("nvram_fa", 4, 6, 0xF, 1, 0, 0x003D0000, 0x00020000, 0x003D0000),
    ("nvram_fa", 4, 7, 0xF, 1, 0, 0x00400000, 0x00040000, 0x00400000),
    ("nvram_us", 4, 8, 0xF, 1, 0, 0x00440000, 0x00040000, 0x00440000),
    ("fw0_sdfs", 4, 10, 0, 1, 0, 0x00480000, 0x00F80000, 0x00480000),
    ("font", 4, 11, 0, 1, 0, 0x01400000, 0x02000000, 0x01400000),
    ("other_re", 4, 12, 0, 1, 0, 0x03400000, 0x02000000, 0x03400000),
    ("clock_re", 4, 13, 0, 1, 0, 0x05400000, 0x06400000, 0x05400000),
    ("power_vi", 4, 14, 0, 1, 0, 0x0B800000, 0x01400000, 0x0B800000),
    ("ring_tes", 4, 15, 0, 1, 0, 0x0CC00000, 0x00300000, 0x0CC00000),
    ("fw0_sdfs", 4, 20, 0, 1, 0, 0x0CF00000, 0x00300000, 0x0CF00000),
    ("fw0_temp", 5, 254, 0, 1, 0, 0x0D200000, 0x00200000, 0x0D200000),
    ("runtimel", 4, 250, 0, 1, 0, 0x0D400000, 0x00100000, 0x0D400000),
)
ACPT_VERSION = 0x0101
ACPT_TABLE_SIZE = 0x2E8          # CRC stored at table_size - 4 = 0x2E4

PART_TYPES = {0: "INVALID", 1: "BOOT", 2: "SYSTEM", 3: "RECOVERY", 4: "DATA", 5: "TEMP", 6: "PARAM"}

# ACTH images checked after a dump: (label, file_id, type, mirror) -> PLAN fallback offset
ACTH_TARGETS = (
    ("fw0_boot", 0x8000, 0x8000),
    ("fw1_boot", 0x20000, 0x8000),
    ("fw0_rec", 0x28000, 0x78000),
    ("fw0_sys", 0xD2000, 0x2EE000),
)
NVRAM_FILE_IDS = {6: "nvram_factory (RO)", 7: "nvram_factory_rw", 8: "nvram_user"}
NVRAM_FALLBACK = ((6, 0x3D0000, 0x20000), (7, 0x400000, 0x40000), (8, 0x440000, 0x40000))
# Item names whose presence is reported (values are never printed).
NVRAM_WATCH_KEYS = ("BT_MAC", "BT_NAME", "BT_LE_NAME", "BT_CFO_VAL", "BARO_HW_OFFSET", "yzl_auth",
                    "FW_VERS", "REC_OTA_FLAG", "OTA_BP", "mag_cal_data")
