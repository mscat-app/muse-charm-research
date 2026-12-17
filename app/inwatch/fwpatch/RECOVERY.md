# inwatch/fwpatch: recovery plan for the patched OTA

This is the procedure for **before, during and after** applying
`firmware/patched/ota_C191_D2_V1_77_1_gxws_crypto.bin` to the DT Ultra 4 Pro (fw 1.77.1 C191 D2,
ATS3085S, board A5S27GLY).

> **Update 2026-12-11 (later):** a static-analysis pass on ADFU entry, the nvram backup and the OTA path
> corrected several points below (eMMC, not SPI-NAND; the leopard `adfus_u.bin`; USB-drop and
> `AT+WRX=ota` do not exist; the watch skips the version check; only BLE delivers an OTA; stock
> actions-adfu cannot reach this eMMC). Where the two disagree, **`RECOVERY_PLAN_en.md` / `RECOVERY_PLAN_ja.md`
> take precedence**. Their verdict for now is **NO-GO** until ADFU round-trip, a raw eMMC dump and a tested
> write-back path exist.

**Status (2026-12-11): none of this has been executed.** Nothing has been written to the watch. Every
step that writes to the watch, sends it an AT command or switches it to another mode needs the owner's
explicit go-ahead at that moment. Approval of an earlier step does not carry over. Steps marked
**UNPROVEN** depend on behaviour that nobody has seen on this unit.

## 0. Failure classes and what covers each

| class | what it looks like | what covers it |
|---|---|---|
| A. Package refused by the updater (bad CRC, unknown partition set, same version) | the update fails or is skipped; the old firmware keeps running | nothing to recover. The validator makes a CRC error unlikely. Partition-set and version acceptance is **UNPROVEN** (section 3) |
| B. Header or size error in `app.bin` | mbrec prints `app head crc fail` / `app data crc fail` / `ih_size=… fail` / `err:code+sdfs=… > …` and does not run the app | fails safe at boot. Whether recovery (fw0_rec) then retries from TEMP, or the unit sits in mbrec, is **UNPROVEN** |
| C. Runtime crash in the patched code | the watch boots, but crashes when an app touches `@system.test` | the blob runs only when an app imports `@system.test`, so boot is unaffected. Remove the trigger (section 5) |
| D. Runtime crash loop at boot | a resident or auto-start app imports `@system.test` (or runs museDirect) on every boot and crashes each time | **the only realistic brick path.** Prevented by the integration rules in section 4, plus museDirect's kill switch. If it happens anyway, the way out is ADFU, which is **UNPROVEN** on a sealed unit |
| E. Interrupted write (battery, BT drop) | an incomplete OTA | the Actions updater stages into fw0_temp and verifies before it touches fw0_sys; an interrupted transfer should leave the old system in place. **UNPROVEN** on this unit |

## 1. Before anything is written

All of these are read-only or local. Each one that touches the watch still needs the owner's go-ahead.

1. **Gating probe** (`../README.md`, "Gating probe"). If WearPro does not implement
   `mas_websocket_*`, stop here: the patch would be useless.
2. **Full copy of the `/1:` FAT area** over USB mass storage, read-only, as the 2026-12-11 backup was
   made: `gui/`, `data/`, `res/`, `ring/`, `logs/` and everything else. Keep `logs/glyphix.log` and
   `gx.log` from just before the write as the baseline.
3. **nvram policy.** The OTA path never touches nvram_fa x2 / nvram_us (BT MAC, factory calibration),
   fw0_rec, fonts or the other partitions that are not in the package. A full ADFU re-flash would
   erase them, and no available tool reads them back (actions-adfu has no dump). So: no ADFU full
   flash without a capture method for these partitions (SWD via `AT+WRX=jtag` is a candidate and is
   **UNPROVEN**).
4. **Rollback package, built and validated** (`./build.sh` step 8 does both):
   * `firmware/patched/ota_C191_D2_V1_77_1_stock_rollback_4part.bin`: the stock TEMP.bin
     (stock app.bin + sdfs.bin) and sdfs_a/c/k, byte-identical, with the **same 4-partition set** as
     the patched package. mbrec and param are left out, so going back never rewrites the
     bootloader or the partition table either. The stock 6-partition OTA would rewrite both on
     every rollback if the updater honours BOOT/SYS_PARAM entries.
   * `validate_ota.py --rollback` must report ALL PASS (31/31 on 2026-12-11). It must also reject
     the patched image in rollback mode, which `build.sh` checks too.
5. **Version numbers.** The patched and rollback packages keep the stock version blocks
   (`1.00_2602280950`, version code unchanged). This is deliberate:
   * The Actions OTA code (`ota_is_need_upgrade`) skips an image when `cur_ver >= img_ver`. If the
     front end applies that rule to equal versions, it refuses the patched image as well, so nothing
     is written. If it accepts an equal version, it accepts the rollback too. Either way the two
     directions behave the same.
   * **Never bump the patched version on its own.** A higher version would make the same-version
     stock rollback "older" and refused, which removes the OTA way back. If a bump is ever needed,
     first build and validate a stock rollback with an even higher version, and confirm that the
     front end accepts it.
   * Before the first patched write, re-applying the **stock-content rollback package** (same
     version as the running firmware) shows whether this front end accepts an equal version and a
     4-partition package. That test writes to the watch, so it needs the owner's go-ahead. Content
     is stock, so the only risk is class E.
6. **Recovery readiness for class D** (from the design doc, section 4): an ADFU entry procedure that
   works on this unit while its app crash-loops (button combination, test pad, USB condition: all
   **UNPROVEN**), a stock `.fw` assembled from the public Actions loader (`adfus_u.bin`,
   `build_firmware.py`), and the nvram plan from step 3. Until this exists, do not integrate
   `@system.test` into anything that runs at boot (section 4).
7. **Battery above 60 %, on the charger if the path allows it**, phone next to the watch, no other
   update or sync running. Do not interrupt a transfer.
8. Re-run `./build.sh` on the machine that will deliver the package. It must end with
   `== all done`: validator 61/61, emu_blob ALL PASS, test_validator 9 cases, rollback 31/31.
   Compare the sha256 of the package with `…gxws_crypto.bin.build.json`.

## 2. Apply paths (least destructive first)

| path | what it needs | notes |
|---|---|---|
| WearPro mock OTA (`checkUpdate` answered locally) | documented only for rooted Android; the test phone is an iPhone | **UNPROVEN** for this setup |
| USB drop: `/1:/ota.bin`, then reboot | USB mass storage; whether the sdcard OTA backend triggers on the file alone, or also needs `/1:/ota_setting.txt`, is not settled | most self-contained; **UNPROVEN** trigger |
| ADFU full flash | assembled `.fw`, nvram plan | erases partitions that are not in the OTA. **Recovery only, never to apply the patch** |

## 3. What to expect after the write

* **UART** (only for someone who has the serial console; this project does not use serial):
  `app off=0x…, size=0x…`, then `app entry=0x100ae2b9` and `app boot`. The entry point is unchanged
  by the patch. `app head crc fail`, `app data crc fail`, `ih_size=… fail` or `err:code+sdfs=… > …`
  mean class B. `load app err` means mbrec could not load the app.
* **Without UART:** the watch boots to the watch face as before. Then copy `/1:/logs/glyphix.log`
  read-only and compare with the baseline. No new errors should appear at boot, because nothing
  imports the patched module yet.
* **TEMP -> fw0_rec expansion (UNPROVEN, low risk):** the inner AOTA that recovery expands from TEMP
  grows from 0x2ee400 to 0x2f0800 bytes. Stock was already 0x400 bytes over the 0x2ee000 fw0_sys size
  (the AOTA holds app.bin + sdfs.bin + headers); the patched one is 0x2800 over. app.bin alone
  (0x2e1400) fits fw0_sys with 52,224 bytes free. The TEMP chunks keep the stock shape (raw
  0x40000, largest compressed chunk 0x2a7f8, same as stock). The TEMP back end lives in fw0_rec,
  which is in neither the OTA nor the public SDK copy at hand, so a buffer limit there cannot be
  checked. The blob cannot be made smaller than stock (it is appended), and packing it would save at
  most a few hundred bytes. If recovery can ever be read out, check its TEMP handling first.

## 4. First use: staged, non-resident, with the kill switch

Never let the first contact with the patched module happen at boot.

1. **Lab app only, not resident, not auto-start.** Install a separate test app that does nothing
   until a button is pressed. Each stage is its own button, in this order, and each one logs
   `[stage] <name> start/done` before and after:
   1. `require('@system.test')` (this runs the blob's module init);
   2. read `version` and `cryptoVersion`;
   3. the crypto known-answer tests: museDirect's `nativeSelfTest(mod)`, which runs x25519 and
      aesgcmSeal/Open once each on fixed vectors;
   4. `random(32)` twice (bounded TRNG wait, see `../native/README.md`);
   5. `open()` + `poll()` + `close()` + `free()` against a test URL, after the gating probe passed.
   After each stage, copy the logs read-only. Stop at the first crash: the stage that has no `done`
   line is the broken contract.
2. **Integration rules for the main app** (enforced by museDirect where it can be):
   * Do not import `@system.test` at module top level. Pass
     `platform.loadNative: () => require('@system.test')`; museDirect calls it lazily.
   * Do not make the Muse app resident or auto-start it until stage 5 has passed on the watch.
   * museDirect's **kill switch** (`config.nativeGuard`, default on) keeps a per-stage counter in
     `@system.storage` (`museDirect.nativeGuard`): `load` (loadNative), `crypto` (self-test), `gxws`
     (the first socket until link.open settles). The counter is incremented and persisted before
     the native call and reset when the call returns. A crash or reboot inside native code leaves it
     up. After 2 such stages, that stage is skipped for good: pure-JS crypto, no native socket.
     `status().native_guard` and `status().native_notes` show this. `resetNativeGuard()` re-enables
     the stage (a settings action, only after a fixed firmware).
   * The kill switch assumes `@system.storage` writes survive a crash or reboot. That is **UNPROVEN**
     on the watch: check it in the lab app (write a counter, reboot, read it back) before relying
     on it.
   * Without a working TRNG, museDirect refuses to connect to the real Muse
     (`status().rng_weak_refused`).

## 5. If something goes wrong

| symptom | action |
|---|---|
| update refused or skipped | nothing was written. Note the error; do not bump versions (section 1.5) |
| boots, but an app crashes when it uses `@system.test` (class C) | stop using that app. Uninstall the lab app or the Muse app through the normal app path, or let the kill switch trip (2 crashes). Then apply the rollback package through the same path |
| boot loop caused by a resident app (class D) | if the app can still be removed before it runs (for example over USB mass storage, by deleting it from `/1:/gui/apps` and `pkgs`; **UNPROVEN** that this is enough), do that and then roll back. Otherwise ADFU: section 6 |
| class B (mbrec refuses the app) | wait for recovery to retry from TEMP; re-apply the rollback package if the watch accepts it. If the unit sits in mbrec: ADFU, section 6 |
| class E (interrupted transfer) | let the watch boot, check the version, then re-apply the same package, or the rollback |

## 6. Last resort: ADFU (UNPROVEN entry, destructive)

Only with the owner's explicit go-ahead, and only after section 1.3 and 1.6 are in place:

1. Enter ADFU: `AT+WRX=adfu` / `reboot adfu` need a working app, so for a crash-looping unit this
   needs the physical entry method from section 1.6.
2. Check that the chip is recognised with a RAM-only load (actions-adfu `switch` / `load`, no write).
3. Write the stock `.fw` assembled from the public loader. The bootloader is written last, so an
   interrupted write can be retried from ROM download mode.
4. Restore nvram from the capture (BT MAC, calibration) if the re-flash erased it.

Without an nvram capture, a full ADFU re-flash would probably leave the unit with a wrong BT address
and lost calibration. That is why section 4 exists: class D must not happen.
