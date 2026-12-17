# inwatch/fwpatch: build and verify the patched OTA

This folder builds the patched firmware image for the DT NO.1 DT Ultra 4 Pro (fw 1.77.1 C191 D2,
Actions ATS3085S). The patch puts two things on the watch's empty `system.test` JS module:

* **gxws**: a JS binding to the dormant native phone-proxied WebSocket client (`gx::MasWebsocketClient`).
* **Native crypto** from `../native`: X25519, AES-256-GCM and the hardware TRNG.

It then checks the result offline in several independent ways.

**This is build-only.** Nothing in this folder talks to a watch, a serial port, a USB disk or a
flashing tool. The stock OTA is only read. Vendor-derived output (the patched OTA, the unpacked
layers, the test variants) goes to `firmware/patched/`, never into `muse-app/`. `fwpatch.py` refuses
to write vendor-derived data into a `muse-app` or `muse-charm-research` path.

## Run

```sh
./build.sh          # about 2 minutes; every step must pass
```

| step | what it does | tool |
|---|---|---|
| 1 | Unpacks the stock OTA and checks every layer. Repacks each layer and requires the stock bytes back exactly: outer AOTA, TEMP LZMA chunks, inner AOTA, ACTH checksums | `tools/fwpatch.py extract` |
| 2 | Re-checks every firmware address the blob uses (29 functions, 4 data words, 1 string) on the stock `app.bin`, plus the TRNG HAL identification | `tools/verify_addrs.py`, `../native/tools/trng_evidence.py` |
| 3 | Compiles `src/gxws.c` with `-DGXWS_WITH_CRYPTO`, which #includes `../native/crypto_bind.c` as one translation unit. Links the result at VA 0x102dee80, builds it twice to prove the build is reproducible, and checks there are no undefined symbols | clang, `tools/minilink.py` |
| 4 | Patches `app.bin` and rebuilds inner AOTA -> TEMP.bin -> outer ota.xml -> outer AOTA | `tools/fwpatch.py build` |
| 5 | Runs the **independent validator** (61 checks, shares no code with the builder). Output: `firmware/patched/<name>.bin.validate.txt` | `tools/validate_ota.py` |
| 6 | Takes the appended code **out of the final OTA** and runs it on unicorn's Cortex-M33 model. Every firmware function it may call is emulated at its absolute address, and the TRNG register block is emulated (36 checks) | `tools/emu_blob.py` |
| 7 | Validator negative tests: 8 deliberately broken variants (most with every CRC recomputed) must be rejected, and the stock-partition-set variant must pass | `tools/test_validator.py` |
| 8 | Builds the **rollback package** (stock content, the same 4-partition set) and validates it with `--rollback` (31 checks); the patched image must fail that mode | `tools/fwpatch.py rollback`, `tools/validate_ota.py --rollback` |
| 9 | Lists who imports `@system.test`: the firmware layers, plus the backup of the watch's `/gui` apps if it exists | `tools/scan_system_test.py` |
| 10 | Builds the two **TEMP-only packages** (only fw0_temp, file_id 254), each twice, and requires byte-identical results | `tools/temp_only.py` |
| 11 | Validates them with the validator's separate `--temp-only` code path (51 checks stock, 56 checks patched); the patched package must fail `--expect stock`, the 4-partition package must fail `--temp-only` | `tools/validate_ota.py --temp-only` |
| 12 | TEMP-only negative tests: 18 broken variants must be rejected, both TEMP-only packages must pass | `tools/test_validator.py --temp-only-*` |
| 13 | Confirms the 4-partition outputs are unchanged (rollback_4part sha256 `a2e9398a...`, fatal; gxws_crypto `d3b77959...`, a note if the blob sources changed) | `build.sh` |

`build.sh` runs with `pipefail`, so any failing step stops it, even when its output is piped.

Python: `LINK_PY` and `EMU_PY` default to `inwatch/.venv/bin/python`. Create that environment once
with `../tools/setup_venv.sh` (pip install of `../tools/requirements.txt`: pyelftools 0.32,
capstone 5.0.9, unicorn 2.1.4), or offline with `../tools/setup_venv.sh --from-venv <dir>...` from
existing virtualenvs of the same Python. The 2026-12-11 venv was made offline that way from the
earlier runs' environments, so nothing depends on the session scratchpad any more. Other overrides:
`STOCK`, `OUTDIR`, `NATIVE`, `BACKUP_GUI`.

Output (2026-12-11, reproducible):

* `firmware/patched/ota_C191_D2_V1_77_1_gxws_crypto.bin`: 35,363,328 B, sha256 `d3b779595d31db89…a05b0b4ef98ffc07bf9ffcb0a8dd3b87`.
* `firmware/patched/ota_C191_D2_V1_77_1_stock_rollback_4part.bin`: 35,357,184 B, sha256 `a2e9398a9bc760ce…c622dd42ff33b6628781ffbdd6ea1878` (stock content, the way back; see `RECOVERY.md`).
* Each file with `.build.json`, `.validate.txt` (and `.emu.txt` for the patched one) appended to its name, holding the reports.
* `firmware/patched/work/`: the unpacked stock layers and the patched `app.bin`.

**Before anything is written to a watch, read `RECOVERY.md`.**

## TEMP-only packages (the intended delivery format)

The 4-partition packages above also carry sdfs_a / other_res / sdfs_k, which the watch rewrites live
while the package is received (~50 MB erased; an interrupted transfer leaves resources half-written).
The TEMP-only packages carry only `TEMP.bin` (fw0_temp, file_id 254). TEMP.bin holds the inner AOTA
(`app.bin` -> fw0_sys, `sdfs.bin` -> fw0_sdfs); the inner difference between stock and patched is
`app.bin` only, so TEMP-only covers both directions. Recovery plan 0.5 / 1.2.

* `firmware/patched/ota_C191_D2_V1_77_1_stock_rollback_temp1.bin`: 1,700,864 B, sha256
  `935955859420f4162acc0cfb51b94de6573d5e7954ef16689e433cf757014f80`. TEMP.bin byte-identical to stock.
* `firmware/patched/ota_C191_D2_V1_77_1_gxws_crypto_temp1.bin`: 1,707,008 B, sha256
  `0ae975a2e6b0a4764c634f960620264e43fbd3b2d68a2fb7538de4cc4ba76277`. TEMP.bin taken byte for byte from
  the patched 4-partition package (never re-encoded); its inner app.bin must equal `work/patched/app.bin`.

Format (`tools/temp_only.py`): outer AOTA = [ota.xml, TEMP.bin]; the stock header flag and version
block (0x40..0x200, version name and board `A5S27GLY`) are kept; header / data / directory CRCs are
recomputed with the Actions `build_ota_image.py` algorithm (the same code round-trips the stock image).
The outer ota.xml is the stock text (CRLF, tabs, firmware_version block) with every partition block
except TEMP removed, `partitionsNum` 1 and TEMP `file_size` = `orig_size` = length, `checksum` =
crc32(TEMP.bin).

`validate_ota.py --temp-only --expect stock|patched [--blob build/blob.bin]` (separate code path, no
builder code): file_id whitelist {254}, hard fail on file_id 1/2/3 (or types BOOT / SYS_PARAM /
RECOVERY) and on any other partition or AOTA entry; outer AOTA magic / header CRC / data CRC / entry
CRCs; ota.xml text equals stock minus the non-TEMP blocks; size and checksum of TEMP.bin; board
`A5S27GLY` in the outer and inner ota.xml and in both version blocks; LZMA chain; inner AOTA with
exactly ota.xml / app.bin / sdfs.bin and inner file_ids exactly {4, 5}; ACTH header and data sums,
**data_size != 0**; sdfs.bin byte-identical to stock; stock: TEMP.bin, inner ota.xml and app.bin
byte-identical; patched: inside the stock range only the ACTH size/checksum fields (0x18..0x24) and
`system.test.require` (0x26e1a8) differ, ksdfs untouched, the appended region equals the blob, blob
allow-list check. Prints the package sha256.

Not proven: that the watch's OTA front end and fw0_rec accept a TEMP-only package (it has never been
sent to a watch). Static reading finds nothing that requires the resource partitions
(`ota_temp_part_is_upgrade` looks only for TEMP), but this is INFERRED. The rehearsal (plan G8) with
the stock TEMP-only package is what would prove it.

## 日本語: TEMP 単独パッケージ

* 目的: 4 パーティション版は受信中に sdfs_a / other_res / sdfs_k を書き換える（約 50 MB 消去。転送が
  途中で切れるとリソースが壊れたまま残る）。TEMP 単独版は `TEMP.bin`（fw0_temp, file_id 254）だけを
  含むので、受信中に動作中のリソース・ブートローダ・パーティション表には触れない。
* 出力（`firmware/patched/`、muse-app の外）:
  * `ota_C191_D2_V1_77_1_stock_rollback_temp1.bin`（stock の TEMP.bin とバイト一致。戻し用）
  * `ota_C191_D2_V1_77_1_gxws_crypto_temp1.bin`（パッチ済み TEMP.bin。4 パーティション版から無変更で取り出す）
  * それぞれ `.build.json` と `.validate.txt` 付き。sha256 は上の英語節を参照。
* 実行: `./build.sh`（約 2 分）。手順 10〜13 で、2 回ビルドしてバイト一致を確認し、独立検証器の
  `--temp-only` モードで検証し、壊した 18 種類が全部拒否されることと、既存の 4 パーティション版の
  sha256 が変わっていないことを確認する。
* 検証器が拒否するもの: file_id 1/2/3（BOOT / SYS_PARAM / RECOVERY）や 254 以外の項目、ota.xml に無い
  AOTA 項目、CRC 不一致、ACTH の data_size == 0、ボード名が A5S27GLY でないもの、sdfs.bin の変更、
  stock 範囲のコード変更。
* 未確認: ウォッチ（OTA 受信側と fw0_rec）が TEMP 単独パッケージを受理するかは、まだ一度も試していない。
  静的には妨げる条件は見当たらないが推定にとどまる。確認はリハーサル（stock 版 TEMP 単独、計画 G8）で行う。
  このビルドはウォッチ・USB・シリアルには一切触れない。

## Optional pinned features (added 2026-12-17)

`fwpatch.py build --feature NAME` (repeatable) adds a pinned in-place patch inside the stock range; the default build
is unchanged (build.sh output and validator report are byte-identical to 2026-12-12). The validator keeps its own
table and accepts these bytes only with `--expect-feature NAME`; it then also checks the stock and patched
instruction text with capstone, that the site is not inside an IT block, and the instruction that follows.

| feature | change | why |
|---|---|---|
| `alwayson` | 5 halfwords: 0x10087bea, 0x10024bb0, 0x100e6226 `ldrb rX,[..]` -> `movs rX,#0`; 0x100285ee `beq` -> `b`; 0x100283d6 `bne` -> `b` | Settings "screen timeout = always" (0xff) is no longer replaced by 15 s while the charger is connected |
| `heap900k` | literal 0x1015adb0 768000 -> 921600 (JS_SetMemoryLimit, only user 0x1015ac1c) | experimental; the pools are shared with textures |

The candidates and their checks are kept in private notes; no patched firmware image is published.
Nothing is written to a watch.

## What the patch changes

| layer | change |
|---|---|
| `app.bin` (inner) | 4 bytes at file 0x26e1a8: `system.test` `JsModule::Data.require` 0x1023ee2d -> 0x102dee81 (blob entry `gxws_module_init`) |
| | 9,256-byte blob appended at file 0x2dee80 (VA 0x102dee80..0x102e12a8), padded to 0x2e1400 |
| | ACTH header: img_size 0x2deb44 -> 0x2e10a8, img_chksum -> 0xa966da60, hdr_chksum -> 0xacbdb59a |
| inner `ota.xml` | app.bin file_size/orig_size 0x2e1400, checksum (crc32) 0x41e1f372 |
| inner AOTA | dir + header crc32 recomputed. sdfs.bin unchanged (moves to 0x2e1c00 inside the container) |
| `TEMP.bin` | re-chunked: 12 x 256 KiB XZ (preset 6, CRC64, 'LZMA' 16-byte headers). 9 of 12 chunks are byte-identical to stock. 0x1a0300 bytes, so 392,448 B are left free in fw0_temp (0x200000). The inner AOTA that recovery expands grows from 0x2ee400 to 0x2f0800 B; whether fw0_rec's TEMP back end has a limit there is **not verifiable** (see `RECOVERY.md` section 3) |
| outer `ota.xml` | TEMP file_size/orig_size/checksum. **BOOT (mbrec.bin) and SYS_PARAM (param.bin) are left out**, so partitionsNum = 4 |
| outer AOTA | dir + header crc32 recomputed. sdfs_a/c/k are byte-identical to stock |

Leaving out mbrec and param means that applying this OTA can never rewrite the bootloader or the
partition table. The Actions OTA code (`framework/ota/libota/ota_upgrade.c`) walks only the files
listed in the manifest. `fwpatch.py build --keep-boot-param` produces the stock set of 6 partitions
instead, with mbrec and param byte-identical to stock. The validator accepts both, and
`test_validator.py` checks this. Whether this watch's OTA front end (WearPro or a USB-drop OTA)
accepts a 4-partition package is **not proven**.

The firmware version strings are left unchanged (`1.00_2602280950`, board `A5S27GLY`), in the patched
package and in the rollback package alike. Do **not** bump the patched version alone: the stock
rollback would then look older and could be refused (`ota_is_need_upgrade` skips `cur_ver >= img_ver`).
`RECOVERY.md` section 1.5 explains why equal versions keep both directions symmetric, and how to
check the front end with the stock-content rollback first.

**Version label inside app.bin (added 2026-12-11).** Separate from the package version block above, the
watch's own version string `1.77.1.88216R` (app.bin 0x27f4ca, the only version string in the firmware;
WearPro shows its first three fields) is lowered by one byte to `1.77.0.88216R` in the patched build.
WearPro asks the vendor server for the latest firmware of product 88216 (answer: V1.77.1) and offers it
when the watch reports something older, so a watch running the patched OS should be offered the official
V1.77.1 as an ordinary update, which restores stock without any proxy. `88216` (PRODUCT_MATCH_NUM) is not
touched: changing it makes the firmware reset its stored settings. The on-watch updater itself ignores
versions (no_version_control), so the label affects only WearPro's offer. Build with
`fwpatch.py build --keep-version` to keep 1.77.1; the validator then needs `--expect-version 1.77.1`.
WearPro iOS's exact comparison rule is not proven; the first install of the patched OS shows it.

## JS API on `system.test` after the patch

```
version "gxws-0.1"
open(url, headerLines[, maxMsg]) -> handle | -1      headerLines: "Authorization:Bearer <tok>\r\n"
send(h, ArrayBuffer|string[, opcode]) -> int (<0 error)
close(h[, code, reason]) -> int
poll(h) -> undefined | {event, code, opcode, dropped, data}   event 2 = closed, 3 = error (0/1 inferred open/message)
           data: string (opcode 1), ArrayBuffer, or undefined for an empty non-text event (open, local close)
pending(h) -> int,  free(h) -> 0
cryptoVersion "gxcrypto-0.1"
x25519(scalar AB32, point AB32) -> AB32 | null
aesgcmSeal(key AB32, nonce AB12, ad, pt) -> AB | null
aesgcmOpen(key AB32, nonce AB12, ad, ct) -> AB | 0 (empty plaintext) | null
random(n 1..4096) -> AB | null      (null also when the TRNG ready bit does not come within the bounded wait)
```

Hardening in `src/gxws.c` (review fixes, 2026-12-11):

* **Handles are checked before any memory access.** A handle must be 4-byte aligned and lie in the
  same 16 MiB window as a fresh `operator new` block (the heap every handle comes from), and the state
  must carry the magic and its own address. `poll(0x40000000)` or any integer outside the heap window
  returns -1/undefined instead of a BusFault. Residual: an unmapped address *inside* the heap's own
  window could still fault; the heap layout is unknown. Only apps that import `@system.test` can try
  this, and a fault reboots the watch (class C in `RECOVERY.md`), it does not brick it.
* **Executor vs free():** the MAS-thread executor allocates its node first, then re-reads the slot
  guard, checks the magic and links the node in one PRIMASK section. `free()` clears the magic and
  takes the queue in the same kind of section **before** it disconnects the Signal and frees anything.
  A late notification is dropped and its node released (emulated). museDirect also waits 500 ms after
  the close/error event before it calls `free()`. A vendor-side emission that is still running inside
  `MasWebsocketClient` while its deleting destructor runs is outside our control; the grace period is
  the mitigation.
* **No zero-length ArrayBuffers:** an empty non-text event gives `data: undefined`.
* **Queue:** 64 events / 200 KiB (was 96 KiB), at least 3 Noise messages of 64 KiB. museDirect asks for
  `maxMsg` 66 KiB and drains in two phases (native queue -> JS array, then decrypt).

`../js` (museDirect) uses this automatically. It uses gxws for the socket. It uses each crypto
primitive only after that primitive passes a known-answer self-test; otherwise that primitive falls
back to pure JS.

## Container and integrity rules (re-derived and enforced by validate_ota.py)

* **AOTA:** magic `AOTA`, header version 0x0100, header 0x400, directory at 0x200 (0x20 B per
  entry: name[12], offset, length, crc32), data from 0x400 with every file padded to 512.
  * header crc32 = crc32(hdr[8:0x200] + dir)
  * data crc32 = crc32(file area); data_size = file length
* **ota.xml (vendor CRLF text):**
  * TEMP: checksum = crc32(TEMP.bin), and orig_size == file_size.
  * sdfs_a/c/k, mbrec, param: checksum and orig_size describe the decompressed data.
* **'LZMA' chain:** 16-byte header (`LZMA`, 16, compressed size, raw size), then an XZ stream (LZMA2,
  CRC64). Raw size is 256 KiB per chunk.
* **ACTHHTCA (app.bin):**
  * img_chksum = ~sum32(file[0x200:0x200+img_size])
  * hdr_chksum = ~sum32(header with +0x20 zeroed)
  * The bootloader model also holds: sum32(img) + img_chksum + 1 == 0 and sum32(header) == 0xffffffff.
  * There is no signature (tlv_size 0, flags 0).
* **Partition table** (stock param.bin, `ACPT`):
  * fw0_sys at 0xd2000, size 0x2ee000. The patched app.bin is 0x2e1400, which leaves 52,224 B free.
  * fw0_sdfs is XIP-mapped right after fw0_sys at VA 0x102ee000. The blob ends at 0x102e1298.
  * fw0_temp is 0x200000.
* **mbrec size limit:** the earlier fw-tool disassembly found a limit L ≥ 0x2fe400 (stock boots), so
  the effective bound is the fw0_sys partition.

## Validator coverage

`validate_ota.py` needs only the stock OTA and the patched OTA. It re-implements every rule above
and then checks the following:

* The patched app.bin differs from stock **only** in img_size/img_chksum/hdr_chksum and the 4-byte
  `system.test` pointer within the stock range. The ksdfs record at 0x2ded44..0x2dee80, which the
  runtime reads at the fixed VA 0x102ded44 (literal at 0x100a1a00), is untouched.
* Unchanged partitions are byte-identical to stock.
* Each TEMP chunk decodes with its CRC64 verified, uses the same LZMA2 dictionary byte as stock, and
  fits the decoder's chunk sizes.
* The blob is checked by recursive-descent disassembly from the patched `system.test.require`:
  * 33 functions, 8,502 of 9,256 bytes. The rest is strings and literals.
  * Function pointers loaded as constants are followed too.
  * Every call or address constant that leaves the blob must be one of the 24 allow-listed firmware
    entry points (all 24 are used) or the PrimitiveObject vtable. `hal_trng_get` is no longer called.
  * Every peripheral address it builds (0x40000000..0x4fffffff) must be a TRNG register
    (0x40020400/404/408).
  * No reachable udf/bkpt/svc.
  * The JS member names are present.

`test_validator.py` shows the checks are not vacuous. These variants are all rejected:

* a flipped byte;
* a changed stock code byte with all CRCs and checksums recomputed;
* a changed ksdfs byte;
* an off-by-one img_chksum;
* a blob call constant retargeted to a non-allow-listed address;
* a blob peripheral constant retargeted from the TRNG to another register (the clock controller);
* `system.test.require` pointed back into stock code;
* a stale inner ota.xml.

## Who uses `@system.test` today

`scan_system_test.py` result:

* The only occurrence in app.bin is the module-name string.
* **Firmware:** the preinstalled App Store package (in sdfs_c) has `modules/test.js` that imports
  `@system.test`.
* **Installed apps (backup of /gui):** App Store, again in apps/ and pkgs/, and NetEase Cloud Music
  (`lib/test.js`).

Both are UI-automation test modules. They use `writeLog`, `wait`, `getByClass`, `click`, `scroll`
and similar, which the stock module does not provide (it is an empty object). So on stock firmware
they cannot do anything without throwing, and the patch adds none of those names.

The NetEase module's atom table also contains `random`, next to `ceil`. That is almost certainly
`Math.ceil(Math.random() * n)`, because `Math` is a predefined QuickJS atom and so does not appear
in the table. It could in theory be `test.random`, but that would be reached only after the missing
`writeLog`/`wait` calls. Risk: low. Not proven by decoding the bytecode.

## What is proven, and what is not

Proven offline:

* Every repack step is byte-exact on stock.
* The patched OTA satisfies every integrity rule the bootloader and OTA code are known to check
  (CRC32 chain, sum32 header model, sizes).
* Only the intended bytes change.
* The appended machine code, as it sits in the final OTA, calls only the 24 reverse-engineered
  firmware entry points and addresses only the three TRNG registers.
* On a Cortex-M33 model with those entry points emulated from their reverse-engineered contracts,
  that code builds the JS object, drives a MasWebsocketClient through its vtable, queues phone
  events, frees everything, and computes correct X25519/AES-GCM. It rejects bogus handles without
  touching their memory, drops a notification that arrives after `free()`, and gives up on a TRNG
  that never becomes ready after a bounded wait (200,000 polls, about 1 M instructions).
* The TRNG sample code follows `hal_trng_get` (0x1009bff4) exactly; `verify_addrs.py` pins that
  function's whole body and literal pool on the image being patched.
* The rollback package holds only stock bytes (TEMP.bin, sdfs_a/c/k), has the same 4-partition set,
  and passes the validator's rollback mode.
* The MPU leaves the blob executable (static reading of the stock image). The MPU region setter
  0x100a2138 has three callers. One (0x100a2218) programs region 1 = 0x10000000..0x10ffffff, the
  whole XIP window, as read-only **executable** (RBAR attribute bits 0x1e, XN = 0). The setter
  enables the MPU with `PRIVDEFENA`. The other callers are region 0 (64 KiB) and the `mpu_set` shell
  command. If the MPU were never enabled, the default memory map would make the code region
  executable anyway.

Not proven (needs the real watch, and the owner's go-ahead):

* The emulated firmware contracts (JsValue ABI, Signal executor signature, slot guard layout,
  MasWebsocketClient vtable semantics) are reverse-engineered, not executed on hardware.
* Whether WearPro (iOS, MAS 2006008) implements `mas_websocket_connect/send/close` and pushes
  events. This is the gating question: see `../README.md`, "Gating probe".
* Whether the OTA front end accepts this package: the 4-partition set, the same version string,
  and the WearPro mock-OTA path, which is documented only for rooted Android. The same holds for the
  rollback package.
* Whether fw0_rec's TEMP back end accepts the 0x2800-byte larger inner AOTA (`RECOVERY.md` section 3).
* Whether `@system.storage` writes survive a crash or reboot, which museDirect's kill switch relies on.
* ADFU re-entry from a sealed, crash-looping unit, and preserving nvram (BT MAC, calibration)
  if a full re-flash becomes necessary.
* Native timing on the real CPU, and TRNG entropy.

## Recovery

See **`RECOVERY.md`**: failure classes, backups, the rollback package (stock content, 4 partitions,
validated), version handling, expected boot logs, the staged first use with museDirect's kill switch,
and ADFU as the last resort. Keep `firmware/ota_C191_D2_V1_77_1.bin` untouched.

## License

The code in this folder was written for this project: CC0-1.0 / public domain. `src/gxws.c` is the
previous bindings run's file plus a `GXWS_WITH_CRYPTO` hook. The container format follows Actions'
Apache-2.0 `build_ota_image.py`, read but not copied. Apart from short verification fingerprints (8-byte function prefixes and a few literal words in
`tools/verify_addrs.py`, and the 2-byte stock halfwords that `--feature` checks), no vendor bytes are stored in this folder.
