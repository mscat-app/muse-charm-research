# 13. Reading and writing the eMMC from ADFU (the recovery safety net)

[日本語](../13_recovery.md) | **English**

On the DT Ultra 4 Pro (Actions ATS3085S "leopard", eMMC storage, firmware 1.77.1), before changing the OS,
I first **built and proved, on the real watch, a way to get back to a working state if something breaks**
(2026-12-11 to 12).

> ⚠️ Use at your own risk. These procedures touch the storage directly. If you change the steps, or try them on
> another model or firmware version, the watch may stop booting. Even on the same model and version (1.77.1),
> try reading only first and leave writing for last.

## What now works (all confirmed on the real watch)

| Step | What | Result |
|---|---|---|
| G3 | Enter ADFU (recovery mode), place the loader in RAM, return to normal by reset | ✅ back to normal mode in about 11 s |
| G4 | Read the eMMC | ✅ failed the first time → root cause found and fixed |
| G5 | Full backup of the first 4.5 MB (boot, partition table, recovery image, OS, settings) | ✅ two reads identical, 18 checks passed |
| G6 | Write (write back the bytes just read, to the same place) | ✅ not a single byte changed in the important regions |
| G6b | Prove writes really persist (write a test pattern, read it back, restore) | ✅ persistence proven |

This confirms that **even if a modified OS fails to boot, the backup can be written back from ADFU.**
Writing a modified OS itself (G8 onward) has not been done yet.

## How it works

1. **Enter ADFU**: with the watch connected in charging mode (USB CDC), send the AT command `AT+WRX=adfu`.
   The watch reboots into the ROM's ADFU mode (USB `10d6:10d6`). Nothing is written to storage on the way in.
2. **On a Mac, ADFU never times out by itself**: the ROM has an 11-second return-to-boot timeout, but it is
   disabled once the host completes USB SET_CONFIGURATION (ROM 0x5a90 writes 0x2ff60aa8; the check is at 0x1814).
   macOS does that automatically, so **once you are in, you must end the session yourself**.
3. **Put the loader in RAM**: write the leopard loader `adfus_u.bin` from Actions' public SDK
   (`lvgl/lv_port_actions_technology`, `zephyr/tools/prebuilt/leopard/common/bin/`, 57,188 bytes,
   sha256 `c17c6f67…`) to RAM at 0x2ff70000 and run it. The file is not included here.
4. **Ending**: send the loader's `af` command with sub=1. About 0.23 s later the watchdog resets the watch into
   normal mode. **Do not unplug USB before sending `af`** (the loader runs with the watchdog stopped, so the watch would just hang).

## Why the eMMC could not be read, and the fix (G4)

- The public loader's eMMC init (0x2ff72c40) only tries **three hard-coded pin groups**
  (GPIO8-13 / 18-21,24,25 / 57,58,60-63).
- On this watch the eMMC is on **SD0, GPIO0-3,6,7** (confirmed from the ROM's own init and the OS's pin table).
  That matches a fourth group that already exists inside the loader (0x2ff727a4), but the loop stops at 3, so it is never used.
- So **only the copy of the loader that goes into RAM** is patched in 4 places (8 bytes). The file itself is not changed.

| File offset | Before | After | Meaning |
|---|---|---|---|
| 0x2C48 | `00f062fa` | `00bf00bf` | don't call the GPIO64 output-enable (its role on this board is unknown, so leave it alone) |
| 0x2C5C | `00f066fa` | `00bf00bf` | don't set the GPIO64 output level |
| 0x2C60 | `0024` | `0324` | start with group 3 |
| 0x2CD8 | `032c` | `042c` | stop after group 3 |

The patched sha256 is `6d1b5ed3…`. The tool applies the patch only if every original byte matches and the result hash is correct.

## Cautions for writing (G6 / G6b)

- The write command (`ws`) takes a byte address, the same convention as the read command (`rs`).
- **The loader does not report write failures** (the driver's return value is discarded at 0x2ff74eba). Always read back to check.
- Reads and writes share the same buffer (0x2ff7e510). If a read fails right after a write, the written data
  comes straight back and looks like success. Before the read-back, read a different location with different
  content to replace the buffer.
- If a data phase is cut short, the rest of the data may be parsed as commands. Don't write data that contains
  byte sequences that look like loader commands.
- The erase command (`es`) is not needed (eMMC can be written without erasing). The tool forbids it.

## Findings

- This watch has **neither a backup boot image (fw1_boot) nor a backup partition table (fw1_para)**: both are erased.
  Recovery cannot rely on backups on the device, so the backup you take yourself is the last resort.
- The boot image and the OS on the eMMC were byte-identical to the contents of the official update file.
- The build stamp right after the partition table is still the factory one: **official updates do not rewrite that area**.

## Tools (`app/inwatch/recovery/`)

| Tool | Role |
|---|---|
| `adfu_ro` | ADFU read (`dump`), round trip (`roundtrip`), write check (`canary`, one block only), verification (`verify`). The tool carries its own list of allowed commands and stops anything else right before sending |
| `host` | `adfu_wait.py` watches for ADFU to appear; `at_safe.py` sends only a fixed set of AT commands, matched exactly |
| `restore_plan` | Computes and displays "what to write back where" from your own backup (no communication) |
| `romstub` | Fallback: a tiny program that reads the eMMC using only the ROM's own functions (not used on the real watch) |

Every real-device run needs both `--real` and that step's approval flag. The default is a mock device.

## Don'ts

- **Don't give your backup to anyone or publish it**: it contains secrets unique to that watch, such as Bluetooth
  pairing keys, device credentials and the MAC address.
- Don't send `AT+WRX=partUpan` / `mergeUpan` (re-initialise storage), `AT+WRX=nvram` (can erase the MAC depending on use),
  `AT+WRX=dump` or `AT+WRX=jtag`.
- Don't write a `.fw` built from the SDK template (it overwrites the settings area).
- Don't unplug USB before sending `af`.

## Acknowledgements

These results stand on the public work of the people who opened the way first.

- **purrrock**: firmware unpack/repack (`ATS3085S_firmware_packer`), app installer (`PurrLaunch`),
  hands-on research on a watch with the same chip (`dtg1-glyphix-docs`)
- **sonigeez/actions-adfu**: the Actions ADFU protocol
- **Actions Technology public SDK** (`lvgl/lv_port_actions_technology`): the leopard loader and BROM
