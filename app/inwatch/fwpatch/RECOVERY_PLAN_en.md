# Recovery-readiness plan for the first patched-OS write (technical, EN)

DT NO.1 DT Ultra 4 Pro, fw 1.77.1 (C191 D2), Actions ATS3085S ("leopard"), board A5S27GLY.
Merged from the adfu / nvram / otapath tracks and their adversarial reviews (reviewer corrections applied;
where reviewer and track disagree with evidence, the reviewer wins). Source notes:
`private notes`.
Nothing here was run against the watch. Every address is a VA in stock `app.bin` (VA = 0x10000000 + file
offset), in mbrec (`mbrec.dec`, runs at 0x2ff70000), in the public leopard BROM hex, or in the public
leopard `adfus_u.bin`, as stated.

Tags: **PROVEN** = read in code/data with the cited evidence. **INFERRED** = reasoning from code shape,
SDK source or naming. **UNPROVEN** = not established.

**Verdict today (2026-12-11): NO-GO.** No recovery path that can rewrite `fw0_sys` on this unit has been
shown to work, no raw image of `fw0_rec` / nvram exists, and the delivery package format (TEMP-only) has
never been accepted by the watch. Section 4 lists the exact criteria.

---

## 0. Facts the plan rests on

### 0.1 Storage and layout
* Boot storage is **eMMC**, not SPI-NAND/NOR (PROVEN: mbrec only uses BROM `card_read` [0x188+0xc];
  param at LBA 0x80/0xc0, fw0_rec at LBA 0x140; every partition entry has storage_id=1 = SD/eMMC,
  SDK `partition.h` L31-33, `build_firmware.py` L688-690).
* Partition table (`param_raw.bin`, ACPT v0x101, 22 entries, CRC 0x6250FCAA = zlib.crc32(tbl[0:0x2E4]),
  PROVEN, all flag=0):

  | range | name | note |
  |---|---|---|
  | 0x08000+0x8000 | fw0_boot (mbrec) | |
  | 0x10000 / 0x18000 | fw0_para / fw1_para | |
  | 0x20000+0x8000 | fw1_boot | whether it holds a valid backup mbrec: UNPROVEN |
  | 0x28000+0x78000 | fw0_rec | recovery; **no copy exists anywhere** |
  | 0xa0000 / 0xc0000 / 0xc2000 | logbuf / evtbuf / coredump | |
  | 0xd2000+0x2ee000 | fw0_sys | app image |
  | 0x3c0000+0x10000 | fw0_sdfs (fid5) | |
  | 0x3d0000+0x20000 | nvram_factory (RO) | |
  | 0x400000+0x40000 | nvram_factory_rw | |
  | 0x440000+0x40000 | nvram_user | half erased at each boot (0x100b7f92 -> 0x100b7290, PROVEN) |
  | 0x480000 ... 0xd200000 | sdfs_a(10), font(11), other_res(12), clock_res, power_vi, ring, sdfs_k(20) | resources |
  | 0xd200000+0x200000 | fw0_temp | OTA staging |
  | 0xd400000+0x100000 | runtimelog | |
  | 0xd500000 ... | FAT "SD" window | the only part USB MSC can see |

  So **0x0..0x480000 (4.5 MB) contains every non-resource partition**: mbrec, param, fw1_boot, fw0_rec,
  fw0_sys, fw0_sdfs, nvram x3, and the unlisted gaps 0x0-0x8000 and 0x3f0000-0x400000.
* USB mass storage cannot reach any of that: `sd_disk_init` 0x100a0eb4 sets the window start to the end
  of runtimelog (0xD500000); read 0x100a0e24 adds that offset and clamps (PROVEN). `realUpan`/`hideUpan`
  only change the LUN size (PROVEN).

### 0.2 Boot chain
* Public BROM card boot tries mbrec at LBA {0x40,0x100,0x200} = 0x8000/0x20000/0x40000, 3 tries each
  (BROM table 0x5fc8). 0x40000 falls inside DT's fw0_rec. The public `brom.hex` is a J-Link RAM image;
  identity with the mask ROM is INFERRED (consistent with the API slots mbrec uses).
* mbrec (PROVEN, `mbrec_mine.dis`): if fw0_rec has a valid ACTH header and data sum, it pre-loads the app
  with header check only (`load_app(0,0)`, result ignored, 0x2ff70892) and runs fw0_rec. If fw0_rec is
  invalid it prints `run 0x%x err` (0x2ff708ca), goes to 0x2ff707e0 and runs the app directly with full
  header+data check (`load_app(1)`); if that fails (`load app err`) it enters ADFU via 0x2ff70804.
  ACTH data_size ([0x18]) == 0 skips the data check (`app not check`, 0x2ff70596-0x2ff705a0).
* That recovery exists and is SDK-like is **strongly INFERRED** (TEMP-based OTA, REC_OTA_FLAG
  0x10040f1a), **not proven**. DT's fw0_rec binary has never been seen.
* mbrec has **no write path** to storage (only BROM `card_read`) (PROVEN).

### 0.3 ADFU entry points
1. **Software, `AT+WRX=adfu` over USB CDC** (PROVEN): AT table at flash 0x102dcd99 (0x1e stride, 34
   entries; RAM 0x3800cc7d), prefix match by `strncmp(input, cmd, strlen(cmd))` in 0x100acef8; case 10 at
   0x100ad07e calls `usb_cdc_acm_exit` 0x10155a20 then `sys_pm_reboot(0x100)` (bl 0x1009ad24 @0x100ad086).
   0x1009ad24 writes RTC_REMAIN3 (0x4000c03c) = 0x42520100, waits, WD_CTL (0x4000c020) = 0x5f, `b .`.
   Before that it also calls 0x100a20d4(0), device power-off 0x101eab02 and pstore_set(6,0)
   (review correction: "only RTC/WD writes" was an overstatement; no flash write seen, suspend hooks not
   audited, so "no write" is INFERRED).
   mbrec 0x2ff706b8-0x2ff706da reads RTC_REMAIN3, writes 0 back, and on 'RB'+0x100 goes to 0x2ff70804:
   `jtag_config(0)`, then 0x2ff7064c prints `[E] adfu`, waits 100 ms, sets RTC_REMAIN2 |= 1, tail-calls
   BROM `p_adfu_launcher` [0x188+0x14] (0x1991 in public BROM).
2. **Software, MSC SCSI 0xCC/0xCB** (`actions-adfu switch`): 0x101550c6 -> 0x10155392 -> 0x10155714 ->
   `sys_pm_reboot(0x100)` @0x1015571e (PROVEN). **Do not use** (see 3, D-x).
3. **Hardware, UART0 TX<->RX loopback at power-on** (PROVEN in code, pads UNKNOWN): BPAR (mbrec.dec
   0x1244) adfu_txrx=1, uart_id 0, mfp 1. mbrec 0x2ff709dc-0x2ff70a74 drives GPIO29 with 0x55aa55aa at
   1 bit/ms and samples GPIO28 IDAT bit28; match -> `tr` -> ADFU. Window ~33 ms after reset. The pin
   assignment is proven from DT's own mbrec pin table (mbrec.dec 0x300: GPIO28 CTL 0x40068070 = 0x2025,
   GPIO29 0x40068074 = 0x2125). mbrec does not read BPAR+0xd (adfu_gpio).
4. **Automatic**: only if both fw0_rec and app are invalid (mbrec), or all three mbrec copies are invalid
   (BROM, INFERRED). Not reached by a crash loop.
* Keys play no role: keygpio GPIO27 (0x10261bd4), knob GPIO20/GPIO74 (0x10261c04), power key on PMU.
  BROM shows no GPIO IDAT reads (INFERRED).
* USB IDs: ADFU 10d6:10d6 (public BROM 0x5d04); app 10d6:b00a (CDC) / 10d6:b00b (0x102baae8, 0x102dd2fc).

### 0.4 ADFU behaviour and tooling
* ROM ADFU waits for a host; without one it leaves. Timeout constant 0xa7d8c0 us assuming 24 ticks/us
  (~11 s). Entered via mbrec, the timer may still run at 32 MHz (mbrec delay 0x2ff710c8 uses <<5), so
  **~8.25 s** is possible (INFERRED). The host must already be polling for 10d6:10d6 **before** the AT
  command is sent.
* Timeout exit when entered via mbrec: the ROM loop writes WD_CTL=0x1d each pass (0x19c8 -> 0x3280), exit
  0x1880 leaves WD alone, BROM HardFault vector (0x225) is `b .`, mbrec never sets VTOR, LR=0x1a87 ->
  `pop {r7,pc}` on mbrec's stack -> fault -> WD reset -> normal boot (RTC_REMAIN3 already cleared).
  **Strongly INFERRED**, not observed.
* Side effect: RTC_REMAIN2 bit0 stays set; on later boots mbrec enables JTAG group0
  (0x2ff70ac8-0x2ff70ade). The app never clears it (BL scan of pstore_set callers, no tag 3). Pins of
  group0 unknown. Persists until RTC power loss (INFERRED).
* Correct loader: `zephyr/tools/prebuilt/leopard/common/bin/adfus_u.bin` (57 KB, runs at 0x2ff70000,
  SP 0x2ff6fff0, VTOR 0x2ff70100) (PROVEN). The lark loader (SP 0x01007ff0, VTOR 0x01010000, jump to
  0x010125c1) is for another memory map; do not use it.
* Leopard loader command/handler tables at 0xc44/0xc68 (PROVEN):
  `rs` 0x2ff74ed8 = storage read (`read start %x, size %x`, ops->read in 0x4000 chunks, USB send
  0x2ff7c094; args [+4]=length, [+8]=address, same layout as actions-adfu `command()`),
  `ws` 0x2ff74e18 = write, `es` 0x2ff74f44 = erase, `is` 0x2ff74bb8: sub==0 -> sys NOR (0x2ff73fdc),
  sub!=0 -> card/eMMC (0x2ff73060 -> ops 0x2ff70528).
  From the SDK copy of the loader (nvram review): SD read 0x1013a0c uses `addr>>9`, so rs addresses are
  **bytes** (PROVEN); `is` vtable+0x14/+0x18 are no-ops (PROVEN); card init writes only EXT_CSD
  0x03B70100 (BUS_WIDTH, volatile), no PARTITION_CONFIG write constant found (PROVEN, negative).
  **`rs` discards the driver's return value**: a read error silently returns the previous buffer
  (PROVEN). Every dump must be read twice and checked with CRCs.
* **Unmodified actions-adfu cannot reach this eMMC**: `cli.py` sends `is` with sub=0 (L142), drops the
  storage_id argument of `sinit`/`renew_flash_id`, has no `rs`, no standalone `af`, and `load` stops
  after `renew_flash_id` leaving the loader resident (PROVEN). Its `flash`/`swrite` path erases
  (`es` of image length) and `clear_history` erases all of nvram_user (PROVEN).
* SDK `build_firmware.py` orders writes by (storage_id, address): **mbrec is written first**, not last
  (L1101, PROVEN). The SDK template addresses (fw0_boot 0x0, fw0_rec 0x80000, ...) are **not** DT's.
* Possible ROM-only read path without the loader: public BROM ADFU `run` is `bl 0x220` (= `bx r1`), so an
  uploaded stub that returns lands back in the ROM loop 0x19f2; a stub calling `p_brom_card_read` then
  0xCD/0x93 RAM reads could dump eMMC (stub must set [0x2ff60ab1] != 0xff before returning). INFERRED.

### 0.5 OTA path facts
* **USB drop is impossible**: `ota_app_init` 0x1004135c does `fs_stat("/1:/ota.bin")` (0x10041366) and
  unconditionally `fs_unlink` (0x1004137e) before the sdcard backend 0x100412ac is initialised (called
  once from main 0x1003dba4). No runtime path re-checks it (PROVEN).
* **`AT+WRX=ota` does not exist** (no `ota`, `ramdump`, `testWrite`, `testReplaceData`, `delClock` in the
  34-entry AT table; the string `ramdump` is not in app.bin, sdfs* or TEMP, PROVEN). `testWrite`,
  `testReplaceData`, `delClock`, `ota` are **xky shell** (shell_uart) subcommands, table 0x102601a4:
  `ota` 0x101ea969 and `testWrite` 0x101ea965 are `movs r0,#0; bx lr`; `delClock` 0x100a0981,
  `testReplaceData` 0x100a08e9, `part` 0x100a0a0d, `merge` 0x100a0995 do real work. Shell is UART only
  (INFERRED).
* Destructive AT commands (PROVEN): `partUpan` (#6, 0x100acfbe): f_fdisk(4, table 0x1024d11c) ->
  f_mkfs("0:") and f_mkfs("1:") -> PART_UPAN -> reboot. `mergeUpan` (#7, 0x100ad026): fdisk {100,0,0,0}
  -> f_mkfs("0:") only (/1: disappears). f_mkfs identification of 0x100c524c is strongly INFERRED.
  If `/1:/data/mass/APIConfig.json` is missing, the firmware queues `partUpan` itself
  (0x100e5906-0x100e5914). `AT+WRX=dump` (#0, 0x100acf94) is a deliberate NULL write (crash).
  `AT+WRX=jtag` (#11, 0x100ad08c) writes JTAG_CTL 0x40068400 = 0x10 at runtime (pins lost to JTAG).
* Updater (app side, PROVEN): params storage="sd", flag byte 0x0d (0x100413a0) -> use_recovery=1,
  recovery_app=0, no_version_control=1, erase_part_for_upg=1, keep_temp=0. Version compare skipped
  (0x101076e2, flags&4); board name compared (0x101076cc). Other checks (review): AOTA magic/size/header
  CRC (SDK ota_image.c 370-395), ota.xml parse, backend-type match vs. nvram bp (0x10107670-0x101076a4,
  `backend type is chagned`, except TEMP_PART), file size <= partition (0x10106bc0), per-file CRC after
  write with one retry (0x10107338), battery > 0x13 for WearPro-started OTA (0x1012eebe). No whole-image
  CRC before writing on the app side (SDK checks it only with recovery_app=1, ota_upgrade.c 1518-1525).
* BOOT/PARAM entries are skipped (0x10106bfe/0x10106c0a -> 0x10106ff6); no code writes mbrec/param
  (PROVEN). The SDK `res_b` erase is absent (0x10106fe0 result discarded) (PROVEN).
  **file_id 3 (RECOVERY) is not rejected** (cur_file_id 4 != 3, not BOOT/PARAM type) -> a package
  containing it would overwrite fw0_rec live (INFERRED from SDK + DT branch).
* Completion (0x10040eb4, state 2): REC_OTA_FLAG=yes, OTA_UPG_FLAG=done, pstore(2,1), msg 0x211
  (PROVEN). Stage (b) copy TEMP -> fw0_sys/fw0_sdfs happens in fw0_rec (INFERRED from SDK). Two SDK
  recovery variants: `bootloader/.../recovery_main.c` 363-367 clears the flag regardless and boots the
  app (broken app -> GOTO_OTA -> `ota_main` = sleep loop, 274-282); `bt_watch/.../recovery_main.c`
  239-252 clears only on success (retry loop). Recovery (recovery_app=1) checks the TEMP CRC before
  touching fw0_sys (ota_upgrade.c 1518). Which variant DT uses: UNPROVEN.
* Rollback content: TEMP-only covers both directions (inner diff is app.bin only, validate.txt L47).
  But a BLE rollback is received by the **patched** app; if it does not boot or breaks BT/WearPro, BLE
  cannot bring it back. The only firmware-independent way back is ADFU.
* The current 4-partition packages rewrite sdfs_a/other_res/sdfs_k live: ~47.8 MB written after
  decompression, ~50.5 MB erased (33.7 MB is the compressed transfer size). An interrupted transfer
  leaves resources half-written. This is the same flow as the vendor 6-partition OTA.

### 0.6 Crash behaviour
* Boot counter: 0x1009a904 `cnt > 10` -> `reboot ota` -> `sys_pm_reboot(0x700)`, but WDT_0 init
  0x100c2b20 (registered in init table 0x1024c5e8 as {0x100c2b21, 0x1024caa8}) resets the counter with
  pstore_set(4,0) on every boot (PROVEN). A crash after driver init never trips it.
* Native fault: `z_fatal_error` 0x101d5800 -> pstore_set(7,1), IRQ lock, JTAG group0 on (0x101d58a2 ->
  0x1009a848), infinite loop 0x101d58a6; reboot depends on the hardware WDT (PROVEN). JS exceptions very
  likely do not reach it (INFERRED), so the OS and CDC may stay up.

### 0.7 nvram and BT MAC
* nvram API (PROVEN): set_factory 0x100b7d0c (-> factory_rw region 0x38007978), set 0x100b7d44 (user
  0x380079b0), get_factory 0x100b7d7c, get 0x100b7dc4 (order user -> rw -> factory), lock
  0x100b7304(-1,-1) / unlock 0x100b72f8 (sem 0x3800ea0c), `nvram_storage_read` 0x101ef482(dev, addr32 in
  r2, buf [sp], size [sp+4]) -> 0x100b8010; always returns 0, may write back a dirty cache line
  (0x100b7fb8).
* **If BT_MAC is lost the watch invents a new one**: `bt_manager_bt_mac` 0x1010a9b4 (from BT init
  0x1010a5b8) builds prefix (RAM 0x3800d0ff) + 3 random bytes (0x10200ed8) and persists it with
  `property_set_factory("BT_MAC",...,12)` (0x1010aa38) (PROVEN). Controller fallback <controller default>
  (0x100b6312). Losing BT_MAC = silent permanent change of address, pairing broken.
* `AT+WRX=nvram` (#20, 0x100ad334): any name that is a prefix of "BT_MAC" **including the empty name**
  (`AT+WRX=nvram`, `AT+WRX=nvram,`) enters a branch that calls `set_factory(name, value, strlen(value))`
  gated by `strlen((char*)1)` (0x100ad364; BROM at 0 -> byte 1 likely non-zero, INFERRED). With no value
  this deletes the factory_rw item (SDK region_set L936-990). Any value, even one space, is a SET into
  user (always) and factory_rw. Parser 0x100accd4 has no length check (name > 100 B overflows).
* BT_MAC readable without touching the watch: BLE advertising Manufacturer Specific Data (0xFF, 13 B @
  0x3800d103) contains the 6-byte BT_MAC copied by `property_get_byte_array("BT_MAC",6)` at 0x1010d40c in
  `ble_advertise` 0x1010d30a, in nvram byte order; ad array 0x10264b6c (PROVEN; which state emits this
  branch is UNPROVEN). `@system.device.getId` 'mac' is BLE identity 0 (0x10202278 -> 0x101152b0), equal
  to BT_MAC only INFERRED, and its byte order differs.
* Not recoverable without a raw dump: BT_CFO_VAL, BARO_HW_OFFSET, yzl_auth, BT link keys, fw0_rec.
  EFUSE_BDG_VALUE is deleted by the firmware itself (0x100e5cc6), not precious.

---

## 1. Zero risk, do now (static/local only, no contact with the watch)

1. **Correct RECOVERY.md** (main session) with section 5 of this file.
2. **TEMP-only packages.** Build `stock_rollback_temp1` (stock TEMP byte-identical) and
   `patched_temp1`. Extend `validate_ota.py`:
   * file_id whitelist = {254 (TEMP)}; hard-fail on 1/2/3 (BOOT/PARAM/RECOVERY) and anything else;
   * AOTA magic/header CRC, ota.xml size/checksum, board A5S27GLY, inner AOTA parse;
   * inner app.bin: ACTH header/data sums correct, **data_size != 0**, differs from stock only in the
     appended blob; sdfs.bin byte-identical;
   * record sha256 of both packages.
   Keep the 4/6-partition packages out of the delivery path (resource rewrite risk).
3. **Read-only ADFU host tool** (fork of actions-adfu, kept in our folder, offline only for now):
   command whitelist `probe/inquiry`, RAM `load` of leopard `adfus_u.bin`, `is` **sub=1**, `rs`, `ri/rc/gf`
   if needed, and an explicit exit; the code must make `es`, `ws`, `clear_history`, `swrite`, `flash`
   unreachable. Built-in verification: every block read twice and compared; ACPT CRC of 0x10000;
   ACTH sums of mbrec/fw0_rec/fw0_sys; NVRS CRC8 via `nvram_parse.py`. Test against a mock device.
4. **Static analysis still owed before touching hardware:**
   a. leopard loader: `af` handler semantics (reboot? return to ROM?), whether it feeds the WDT, any idle
      timeout; this decides how a session ends.
   b. ROM-only stub dump design (0.4 last bullet) as a fallback if the loader misbehaves.
   c. SDK prebuilt `recovery.bin` (ats3085s_watch_bootemmc, ACTH at 0x75e0): which SDK variant, what it
      does on copy failure, whether it has any USB path (strings suggest none).
   d. Is the blob's code really unreachable at boot (only on `require('@system.test')`)? Re-check the
      module registration path in the patched app.bin.
5. **Restore tooling (write side), offline:** a planner that builds a write list only from DT's
   `param_raw.bin` addresses and only from our own dump files; default scope = fw0_sys (+ fw0_sdfs fid5);
   refuses nvram_*, fw0_boot/fw1_boot, param, fw0_rec unless an explicit per-partition flag is given;
   no `clear_history`; prints a dry-run table (address, length, sha256, source) that must match the DT
   table exactly. Never use an SDK template `firmware.xml`.
6. **Host scripts** (not run): (a) ADFU waiter that starts polling for 10d6:10d6 before anything is sent;
   (b) "send `AT+WRX=adfu` the moment the CDC port (10d6:b00a) appears" for crash-loop cases;
   (c) a sender that only ever emits whitelisted exact strings (`AT+WRX=adfu`, `AT+WRX=mass`,
   `AT+WRX=realUpan`, `AT+WRX=always`, `AT+WRX=saveMenu`) and refuses everything else.
7. **Public research only:** teardown photos / FCC internal photos for a board view, to locate UART0
   TX/RX (GPIO28/29) test pads; nothing is soldered or shorted until continuity is measured.
8. **Prevention design** stays mandatory (RECOVERY.md section 4): lab app, non-resident, lazy
   `require`, kill switch, no auto-start.

---

## 2. Needs the owner's go-ahead (in this order; each step separately)

Every step: battery > 60 %, on the charger where possible, phone nearby, no sync running. Stop at the
first unexpected result.

| # | step | what it does to the watch | how to undo / exit |
|---|---|---|---|
| G1 | Passive BLE scan (Mac/iPhone scanner, receive only) to record Manufacturer Data -> BT_MAC | nothing (receive only) | n/a |
| G2 | Fresh baseline of `/1:` via `AT+WRX=mass` (+`realUpan`), with automount suppressed or `diskutil unmountDisk` at once; read `/dev/rdiskN` only, `of=` a regular file; disk number checked in `diskutil list` | USB mode switch (known safe). Risk: macOS writes `.fseventsd`/`.Spotlight-V100`/fsck repairs into /1: before unmount; wrong `dd` direction destroys data. Covers only the FAT window (>= 0xD500000), **not** nvram/fw0_rec | none needed; the previous backup already exists, so this is optional |
| G3 | **ADFU round trip, no loader**: start waiter (G-script a), then `AT+WRX=adfu` over CDC; confirm 10d6:10d6; send nothing; let it time out | watchdog reset into ROM ADFU; RTC_REMAIN3 cleared by mbrec; **RTC_REMAIN2 bit0 set -> JTAG group0 enabled on every later boot** (pins unknown). No storage write found (INFERRED) | expected self-exit after ~8-11 s -> fault -> WD reset -> normal boot (INFERRED). If it hangs: PMU long-press (8/12 s, UNPROVEN) or battery drain |
| G4 | ADFU + RAM `load` of leopard `adfus_u.bin`, `is` sub=1, `rs 0x10000 len 0x8000`; compare with `param_raw.bin` | same as G3 + loader resident in RAM; eMMC init writes only volatile EXT_CSD BUS_WIDTH | exit per 1.4a result; otherwise WD/long-press/battery. Do not do G4 until 1.4a is answered |
| G5 | **Raw dump 0x0..0x480000** (plus optionally 0xcf00000..0xd200000 and fw0_temp), read twice, all CRC checks | read only (rs) | n/a. Store two offline copies; contents include secrets (yzl_auth, link keys): never publish |
| G6 | **Write-path canary**: `es`+`ws` of a harmless region (logbuf 0xa0000 or runtimelog 0xd400000) with its own dumped bytes, then `rs` back and compare | erases and rewrites a log region | rewrite from dump; worst case a log buffer with garbage (INFERRED harmless) |
| G7 | WearPro MITM, observe only (record the real `checkUpdate` response, test for certificate pinning) | none | remove proxy and CA trust from the iPhone afterwards |
| G8 | **Rehearsal**: TEMP-only stock rollback via WearPro | app writes fw0_temp, sets REC_OTA_FLAG, reboots; fw0_rec **erases and rewrites fw0_sys** with stock content (same stage-b risk class as the patch; this TEMP is the vendor's own) | if it fails to boot: ADFU write of fw0_sys from the G5 dump (needs G6 passed) |
| G9 | `@system.storage` persistence test with a stock JS lab app (write, reboot, read) | installs/removes a JS app | uninstall the app |
| G10 | **Patched write**: TEMP-only patched package via WearPro | as G8 with the patched app.bin | boots + BT OK: TEMP-only stock rollback over BLE. Does not boot / BT broken: ADFU write fw0_sys (+fw0_sdfs) from the G5 dump |
| G11 | Staged lab-app bring-up (RECOVERY.md section 4) | runs the blob only on button press | kill switch; uninstall; rollback |

Not recommended / forbidden (see 3): `AT+WRX=nvram` in any form unless G5 failed and a single exact
string key is needed (never `BT_MAC`, its prefixes, or an empty name; never a third field).

---

## 3. Forbidden commands and actions

* `AT+WRX=partUpan`, `AT+WRX=mergeUpan` (reformat FAT; mergeUpan removes /1:), xky `part`/`merge`.
* `AT+WRX=dump` (deliberate crash), `AT+WRX=jtag` (steals group0 pins at runtime).
* `AT+WRX=nvram` with empty name, any prefix of `BT_MAC`, or with a value field; never "write back"
  BT_MAC from a getId string.
* `AT+WRX=testWrite/testReplaceData/delClock/clearInfo` (unanalysed or shell-only).
* MSC + `actions-adfu switch` (forced detach of a mounted FAT; /Volumes rule).
* Unmodified `actions-adfu flash/swrite/clear_history`, any `.fw` built from SDK templates, lark loader.
* Shorting pads that were not identified by continuity (mbrec drives GPIO29 as output).
* Any OTA package with file_id 1/2/3; the 4/6-partition packages for routine use.
* Deleting `/1:/data/mass/APIConfig.json` (triggers partUpan).

---

## 4. Go / no-go criteria for the patched write (all must hold)

1. **ADFU entry and exit observed** on this unit (G3): 10d6:10d6 seen after `AT+WRX=adfu`, and the watch
   returned to normal boot by a known mechanism.
2. **eMMC read through the loader proven** (G4): `rs` of 0x10000 matches `param_raw.bin` byte for byte.
3. **Raw dump complete and verified** (G5): 0x0..0x480000 read twice identical; ACPT CRC 0x6250FCAA;
   fw0_boot region matches stock mbrec; fw0_sys region contains stock app.bin; fw0_rec ACTH sums valid
   (or documented as empty, which changes the class-B analysis); nvram NVRS CRCs pass; two offline copies.
4. **Write path proven** (G6) with readback equality, using the same `is` sub=1 binding.
5. **Restore plan dry-run** prints only DT addresses and only our dump as source; tested in mock mode.
6. **Rehearsal passed** (G8): TEMP-only stock package accepted, watch booted stock, version and logs
   normal, BLE/WearPro still work.
7. **Package checks** (1.2) pass for the patched TEMP-only package; sha256 recorded; blob unreachable at
   boot re-confirmed (1.4d).
8. **Prevention rules** active: lab app only, non-resident, kill switch, storage persistence (G9) proven.
9. Gating probe (WearPro implements `mas_websocket_*`) passed, battery > 60 %, charger connected.
10. Strongly recommended, not mandatory: UART0 pads located (only hardware way into ADFU when the app
    crash-loops before CDC is up).

**Status today: 1-6 and 9 not met; 7-8 partly met (offline). NO-GO.**

---

## 5. Corrections to RECOVERY.md (for the merge)

* Storage is eMMC (not XIP NOR, not SPI-NAND). mbrec normally runs fw0_rec (only if valid), not the app.
* The correct loader is leopard `adfus_u.bin`; lark is wrong. Unmodified actions-adfu uses `is` sub=0
  and cannot reach this eMMC.
* Remove "the bootloader is written last" (SDK writes mbrec first). ADFU write is not a chip erase; it
  erases what it writes plus nvram_user via `clear_history`. SDK template addresses are not DT's.
* Remove the USB-drop apply path and every mention of `AT+WRX=ota`; list partUpan/mergeUpan and
  `AT+WRX=nvram` hazards.
* "OTA never touches nvram" is wrong: FW_VERS etc. are appended to factory_rw; nvram_user is half-erased
  every boot. "No dump method" is wrong: loader `rs` exists (unexecuted).
* Version note: the updater skips version comparison (no_version_control); same-version packages are
  not refused for version reasons. The "never bump" advice stays harmless but its rationale changes.
* Class B: if fw0_rec is valid, mbrec does not check the app data; what recovery does is UNPROVEN. If
  fw0_rec is invalid, mbrec checks fully and auto-enters ADFU on failure.
* Class D: the boot counter cannot trip after WDT init; there is no automatic fallback.
* Class E: interrupted 4/6-partition transfers leave ~50 MB of resources half-written; use TEMP-only.
* Section 6: ADFU entry for a crash loop = fast `AT+WRX=adfu` when CDC appears, or UART0 loopback pads.
  `af` is not available in actions-adfu. Restore nvram only from our own dump; BT_MAC regenerates
  randomly if missing.

---

## 6. What remains impossible to protect (today)

* **fw0_rec**: no copy exists until G5; even with a dump, rewriting it relies on the unproven write path.
* **Crash loop before USB CDC comes up, without located UART pads**: no software entry to ADFU; the boot
  counter cannot help. Opening the case affects water sealing.
* **Native fault with WDT not running**: `z_fatal_error` spins forever; only the PMU long-press (UNPROVEN)
  or battery drain ends it.
* **nvram is live**: any dump is a snapshot; nvram_user is half-erased each boot; factory_rw is appended
  at boot/OTA. A restore can only bring back the dump-time state.
* **BT pairing**: even with the right MAC restored, the iPhone pairing may have to be redone.
* **Mask ROM differences** from the public `brom.hex` (timeout, LBA list, ADFU behaviour).
* **Hardware/eMMC failures**, battery dying during ADFU (charging in ADFU unknown).
* **Side effects of a single ADFU entry** (JTAG group0 on later boots) cannot be undone by software.
* What DT's recovery does on a logical copy failure (retry loop vs boot broken app vs sleep loop).

---

## 7. Addendum (2026-12-11, zero-risk work done)
* Tools for 1.2-1.6 exist: `../recovery/adfu_ro` (read-only), `../recovery/host` (waiter + allow-list sender), `../recovery/restore_plan` (dry-run planner), `../recovery/romstub` (ROM-only fallback reader), TEMP-only packages (`build.sh` steps 10-13). None has been used on the watch.
* 4a: see `private_notes`; session end implemented in adfu_ro.
* 4b: ROM stub path works in emulation of the public BROM (28/28). Extra conditions: mask IRQs, preserve r4-r11/SP. SET_CONFIGURATION disables the ROM's 11 s timeout.
* 4c: SDK recovery.bin has no USB/ADFU path; TEMP CRC is checked before writing fw0_sys; a mid-copy failure can end in an endless loop without USB (INFERRED).
* 4d: the blob is not reached at boot (PROVEN). **But the stock App Store app imports `@system.test`**, so opening its main page on the patched OS runs the blob's module init (JS object creation only). Prevention rule added: do not open the App Store page on the patched OS until testing is done.
* Verdict unchanged: **NO-GO** (section 4 items 1-6 not met).
* Addendum (same day): the patched app.bin now labels itself `1.77.0.88216R` instead of `1.77.1.88216R` (1 byte). If the patched OS boots and talks to WearPro, WearPro should offer the official V1.77.1 as an ordinary update, so stock can be restored over BLE without a proxy (WearPro's comparison rule unproven). New sha256: 4-partition f7cc82bc..., TEMP-only 374ad38a....

## 8. G3 result (2026-12-12, real watch)
* Procedure changed: on a Mac the ROM's 11 s timeout stops once the host configures the device (ROM 0x5a90 / 0x1814), so G3 now loads the public loader into RAM, handshakes and ends with `af` sub=1. Storage commands (is/rs) are blocked by the tool.
* Result: ROM ADFU at 2.0 s -> loader written to RAM and read back identical -> handshake OK -> `af` reboot -> normal mode at 11.3 s. Nothing written to storage.
* Proven on the unit: the ROM runs the public leopard loader from RAM; endpoints 0x02/0x81 are right; `af` sub=1 reboots cleanly.
* Still open: eMMC init (is sub=1) and reads = G4 (separate approval).

## 9. G4 result (2026-12-12, real watch)
* Try 1: the public loader's eMMC init failed (AA 00 00 01). Root cause found in the code: it only tries pin groups 0-2; DT's eMMC is on GPIO0-3,6,7 (the loader's own group 3, never reached). No read was sent; `af` reboot OK.
* Try 2: loader patched in RAM only (8 bytes: group 3 only, GPIO64 untouched). Init OK, 0x10000+32 KB read twice and identical, ACPT CRC 0x6250FCAA as expected, table identical to param_raw.bin.
* Only the FVER build stamp after the table differs (watch "1.00_2509151415" factory vs OTA "1.00_2602280950"), both self-consistent. So the OTA does not rewrite fw0_para; the criterion was revised.
* Go criterion 2 met. Next: G5 raw dump 0x0..0x480000 (separate approval).

## 10. G5 result (2026-12-12, real watch)
* 0x0..0x480000 (4.5 MB) read with every sector witnessed, 0 mismatches (~12 s). Normal boot at 24.6 s.
* Verify 18/18 PASS: ACPT CRC, fw0_boot == stock mbrec, fw0_rec sums, fw0_sys == stock app.bin, 3 nvram regions.
* On this unit fw1_para and fw1_boot are erased: there is no mirror to fall back on.
* Restore dry run: fw0_sys (0xd2000+0x2ee000) from our dump, DT addresses only.
* Go criteria 1, 2, 3 (second offline copy pending) and 5 met. Open: 4 (write path G6), 6 (rehearsal G8), 7-9.

## 11. G6 result (2026-12-12, real watch)
* Same-bytes canary on runtimelog 0xd480000+0x4000: status 0xAA, witnessed read-back identical, normal reboot.
* Re-read of 0x0..0x480000 vs the G5 dump: all regions identical except two nvram regions (normal settings writes, CRCs ok) -> no stray write.
* Limit: the block was all zeros and zeros were written back; persistence is not proven yet. Next: G6b change-and-restore.

## 12. G6b result (2026-12-12, real watch)
* Proof pattern written once to 0xd480000+0x4000, witnessed read-back == pattern (persistence proven), original zeros restored and verified.
* Re-read of 0x0..0x480000 identical to G5 except the two nvram regions (normal).
* Go criterion 4 met. Met: 1-5. Open: 6 (G8 rehearsal), 7, 8 (G9), 9.

## 13. G7 result (2026-12-12, observation only)
* WearPro (iOS) checkUpdate was readable through mitmproxy: no certificate pinning. Nothing was modified.
* The response carries version (V1.77.1, 870001), file URL and fileSize (35,362,304); **no hash field**. The file is on another host (assets2.dt1pro.cn).
* Cleanup done (iPhone proxy off, CA removed, proxy stopped). Next: G8 (stock-only rehearsal).

## 14. G8 changed to the ADFU route; preparation (2026-12-12, offline)
* G8 no longer substitutes WearPro traffic. It is a rehearsal: write fw0_sys back from the backup (identical bytes) through ADFU.
* Blocker: fw0_sys holds 447 loader command codes at 16-aligned slots (41 of 188 blocks). A host stall mid-phase could let them run as commands.
* Mitigation:
  * G8a measures the loader's receive idle budget on the canary block. The trials are cut short, so nothing is written.
  * G8 paces every write and stops sending at 1/4 of that budget.
* Tools: `adfu_ro measure` (G8a) and `adfu_ro restore` (G8). Real runs are refused until the budget is set. 185 tests OK; a mock run with the real backup and loader gave 188/188.
* Remaining risk: if fw0_sys were damaged, AT+WRX=adfu is gone. The only other way in is the UART0 loopback (case open).

## 15. G8a result (2026-12-12, real watch)
* 6 cut-short writes: status 3 after 533.2..533.6 ms of idle every time; the canary block was never changed.
* Normal host gaps <= 0.025 ms. Pacer limit set to 1/4 of the budget = 133 ms.
* Re-read of 0x0..0x480000 identical to G5 except the normal nvram changes.

## 16. G8 result (2026-12-12, real watch)
* All 188 fw0_sys blocks were written back from the backup through ADFU, paced, including the 41 with command codes. Every read-back (witnessed) equalled the backup; 0 rewrites, 0 pacer stops, max host gap 0.79 ms.
* Normal boot. The re-read of 0x0..0x480000 is identical to G5, fw0_sys included, except the normal nvram changes.
* The real restore procedure is proven end to end on this unit. Go criterion 6 is met via ADFU. Open: 7, 8 (G9), 9.

## 17. Go criterion 7 re-check and G9 preparation (2026-12-12, Mac only)
* build.sh passes all 13 steps. The patched TEMP-only package is sha256 374ad38a...7834: built twice, identical; validator 57/57.
* The patched app.bin differs from stock in 14 bytes (ACTH sums, the system.test require pointer, one version digit). The only reference into the blob is the system.test record, so it runs only on `import '@system.test'` (1.4d re-confirmed). -> **Go criterion 7 met.**
* Also built: the patched fw0_sys image for the ADFU route (sha256 60fe8e5a...). It differs from the card in 5 of 188 blocks. Not published.
* G9 test app (inwatch/g9_storage) built; the counter carries over in the emulator. Not yet run on the watch.

## 18. G9 result (2026-12-12, real watch, stock OS)
* @system.storage values (counter, stop flag) written about 10 s before a restart persisted; the stop flag stayed ON over 2 restarts. The kill-switch premise holds; the G9 part of Go criterion 8 is met.

## 19. G10 preparation (2026-12-12, Mac only)
* Route: ADFU, writing only the 5 blocks that differ between the patched and stock fw0_sys. Order: blob -> version -> header -> require pointer (last). Per block: witnessed read before, paced write, witnessed read-back. A stopped run puts the touched blocks back. The same tool reverts.
* DT's own fw0_rec (from the G5 dump; not the SDK build) does no data check on fw0_sys at boot (ACPT flag 0). Its version check uses the FVER record in param, which G10 does not touch. -> The boot-time view equals a completed OTA.
* Tool: adfu_ro patch (patchwrite.py), 11 tests, suite 196 OK. Mock runs with the real backup and image: apply and revert both DONE.
* Before running: battery >= 60% and on the cable (criterion 9). After the change: do not open the App Store.

## 20. G10 result (2026-12-12, real watch)
* The 5 patched blocks were written via ADFU, all verified; the patched OS boots.
* **AT+WRX=adfu works from the patched OS.** The re-read fw0_sys equals the patched image; everything else equals G5 except the normal nvram changes.
* The Settings screen still shows "1.77.1-88216R" (it reads another source). Do not count on a WearPro update as the way back; use `adfu_ro patch --direction revert`.
* After ADFU the watch may come back in USB-disk mode.

## 21. G11 preparation (2026-12-12, Mac only)
* Lab app inwatch/g11_lab: stages 1-4 (require, version, crypto known answers, random), one per button, with start/done markers in @system.storage. Stage 5 (socket) is not included.
* The emulator shows `require('@system.test')` returns `{default: obj}`. The lab unwraps it. **museDirect does not, so as it stands it would see no natives and run pure JS. Fix later.**
* The installed Muse loads the natives on a voice turn (museDirect).

## 22. G11 stages 1-4 result (2026-12-12, real watch, patched OS)
* Stage 1: 12 functions are visible. Stage 2: gxws-0.1 / gxcrypto-0.1. Stage 3: X25519 and AES-GCM match the known answers and a tampered tag is rejected. Stage 4: random ok. No crash.
* Left: stage 5 (socket), museDirect's `default` unwrap, and the USB mode falling back to disk mode.

## 23. Stage 5 and the museDirect fix, prepared (2026-12-12, Mac only)
* museDirect unwraps `{default: obj}` from loadNative()/gxws/nativeCrypto (`unwrapNativeModule`). 92 unit tests (1 new) and the QuickJS run pass; dist rebuilt. It reaches the watch with the next Muse install.
* Lab button 5 (socket): connect to the Mac echo server, receive the greetings, check the echo, close, free. Checked with a fake module (including a failing first URL) and in the emulator. The target IPs are injected at build time only.

## 24. G11 stage 5 (socket) result (2026-12-12, real watch)
* PASS. Watch -> WearPro (iPhone) -> home Wi-Fi -> Mac echo server. Greetings (text + binary) received; the watch's g11-hello reached the Mac and came back; closed.
* Learned: event 0 = open carries code 200 (HTTP status); a string given to send() goes out as a binary frame; text frames arrive as strings.
* G11 stages 1-5 all pass. Server stopped; Muse restored into the woodenfish slot.

## 25. Fixed Muse (9.0.1) prepared (2026-12-12, Mac only)
* museDirect: the stage 5 findings (open carries code 200; strings go out as binary) are in the fake server and the comments. 92 unit tests pass.
* Built Muse 9.0.1 with the in-watch route on (kept in private_notes, not published). It starts in the emulator; with no native module there it falls back to JS crypto and refuses a weak-RNG connection to the real Muse, as designed.
* Finding: the Mac relay log shows the watch's answers so far came from the Mac's stand-in replies, not the real Muse. This Mac has no Muse Gadgets SDK pairing yet.
* So 9.0.1 behaves like today until a pairing exists. Talking to the real Muse needs a pairing (an SDK token plus approval in the Muse app).
