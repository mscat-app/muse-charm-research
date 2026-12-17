# 12. Putting the relay inside the watch (a small addition to the OS)

[日本語](../12_inwatch_relay.md) | **English**

A way for **the watch to talk to Muse's cloud by itself**, with no Mac and no cloud relay.
The code is in `app/inwatch/`. **It has not been written to the real watch yet** (all tests were on a computer and in the emulator).

## Why the OS has to be touched
Muse's internet gadget way keeps a WebSocket open all the time and runs Noise encryption (X25519 + AES-GCM) on top of it.
The app JS in firmware 1.77.1 has no WebSocket (`@system.websocketfactory` exists only in the emulator).

But the firmware still contains an unused **`gx::MasWebsocketClient`**. This part makes WearPro on the phone do the
WebSocket work for the watch (RPC names `mas_websocket_connect/send/close`), and it can send any headers and binary data.
So **the entry point (4 bytes) of the empty `@system.test` module is pointed at a small program of about 9 KB added at the
end**. This program gives JS a WebSocket and fast crypto (X25519, AES-256-GCM, hardware random numbers).

## The 3 parts
| Part | Where | What it is | What was confirmed |
|---|---|---|---|
| Watch-side relay (JS) | `inwatch/js` | The Muse gadget SDK steps ported to QuickJS 2021. Token refresh, Noise_XX, link.register, chat, through to playing the TTS MP3 | Node unit tests 91/91; 24/24 on the same QuickJS 2021 as the watch (no BigInt); end-to-end success in the emulator against a fake Muse (using the SDK's crypto code) (the reply MP3 matched byte for byte; the 2nd time reused the connection) |
| Crypto (C) | `inwatch/native` | X25519, AES-256-GCM, TRNG (the same register steps as the vendor's HAL) | RFC 7748 (including the 1,000,000-iteration test), the GCM spec tests, the SDK's Noise test data, 12,054 differential cases matching node:crypto, runs under Cortex-M33 emulation, the execution path does not depend on secret values |
| OS patch tools | `inwatch/fwpatch` | Building the small program, appending it to app.bin, recomputing checksums, rebuilding the OTA, an independent verifier, an OTA to undo the change | Unpacking and rebuilding the official OTA matches byte for byte at every layer. The modified build passes the verifier 61/61; all 9 kinds of broken OTA are rejected; the undo OTA passes 31/31. Two builds match byte for byte |

## Safety design
- **Does not run at boot**: the small program runs only when an app loads `@system.test`. The parts that run at boot, such
  as the launcher, do not use `@system.test` (confirmed by disassembly).
- **The bootloader and partition table are not rewritten**: the modified OTA contains only app and sdfs.
- **A wrong checksum is rejected before boot**: the bootloader's sum32 check, when it fails, stops with the old state kept.
- **Automatic kill switch**: if the native part (loading, crypto self-test, first connection) crashes twice in a row, it is
  not used after that (the app switches to a route that runs in JS only).
- **Self-test**: native crypto is used only after it has been checked against known answers at start.
- **No connection with weak randomness**: if the hardware RNG is not available, it does not connect to the real Muse (so
  the keys cannot be guessed).
- **An undo OTA** has been made in advance (same contents as the official one, laid out like the modified build with 4 partitions).

## What must be checked before writing (in order)
1. **Does WearPro (iPhone) implement `mas_websocket_*`?** -> **Confirmed on 2026-12-11: it does.**
   - Tried 3 times with a test app (`app/inwatch/probe_rpc`) on the official firmware. A name that does not exist gave
     `data:""` (empty) every time, while `mas_websocket_connect` and `close` returned `{"result":0}` and `send` returned a
     negative value (because the target was not open yet), all in UBJSON form. Replies took 100-200 ms.
   - Right after connect, the watch log showed `mas.msg: not find receive`. This reads as: the phone sent the connect
     result event back to the watch, but the test app had no receiver for it (in the modified build, MasWebsocketClient
     registers a receiver).
   - Next, a receiving WebSocket server (`app/inwatch/probe_rpc/ws_echo_server.py`) was set up on the Mac and the watch
     was told to connect to it (stage 2). **Nothing reached the Mac.** In the watch log, the event the phone sent back had
     an empty target (nothing after `not find receive `).
   - `@system.rpc` wraps the content as `{appId, params:"<JSON string>"}`, so the phone side most likely could not read the
     target `socket_id` or the destination `url`. In other words, the phone service reads the same shape as the native
     part (with `url`, `header` and `socket_id` at the top level).
   - So an outside connection and a data round trip can only be checked from the native part (gxws in the modified OS).
     This is as far as the official firmware can go.
   - On the official firmware, call it from a test app with `@system.rpc` and see whether the log fails differently than
     for a name that does not exist (the log is `/1:/logs/glyphix.log` over USB).
2. Back up the whole `/1:` of the watch and the nvram (Bluetooth MAC address, calibration values).
3. Check whether the recovery mode for a bricked watch (ADFU) can be entered with the buttons.
4. When all of this is ready, write **only after getting the owner's explicit OK**. Detailed steps: `app/inwatch/fwpatch/RECOVERY.md`.

## Adding it to the app
- The relay goes into the Muse app only when `logic/inwatch.local.json` contains `{"enabled": true}` and `gen_ux.py` is run
  (it is not in the normal build for watches on the official firmware).
- The route used when you call Muse is **Muse inside the watch -> cloud relay -> Mac relay**. If the in-watch route fails
  twice in a row, it falls back to the other routes.
- On the in-watch route, recording is taken as PCM, wrapped in WAV and sent to Muse. The reply MP3 is saved to
  `internal://files/muse_reply.mp3` and played.
- The first time only, calling Muse while `inwatch/tools/hand_identity_to_watch.py` runs on the Mac hands the pairing made
  on the Mac over to the watch. The token is replaced on every use, so after the handover the Mac's `pairing.json` must
  be made unusable (two machines using the same pairing make each other's tokens invalid).

## Not yet confirmed
- It is confirmed (above) that WearPro iOS answers `mas_websocket_*`. Whether it really connects to an outside wss:// and
  data goes both ways is not confirmed.
- Whether the real watch's recorder follows `format: 'pcm'` (if not, it falls back to another route automatically).
- Whether the relay (about 215 KB of source) fits in the real watch's JS heap (about 768 KB). This will first be checked
  with a separate test app.
- Whether WearPro can carry messages larger than 25,600 bytes. How large the TTS frames sent by the real Muse are.
- Whether the recovery partition (fw0_rec) can unpack the slightly larger inner OTA (0x2ee400 -> 0x2f0800) without problems.
- TLS ends on the phone side, so WearPro can see the token (accepted as a premise of this approach).

## Recovery preparation before writing (research on 2026-12-11, static analysis only)
Details: `app/inwatch/fwpatch/RECOVERY_PLAN_ja.md`. The current verdict is **no writing (NO-GO)**.
- **Repair mode (ADFU)**: entered with `AT+WRX=adfu`. Nothing writes to storage on the way in (checked in the code). It
  cannot be entered with the buttons. When the OS does not run at all, the only physical way in is to connect UART0 TX and
  RX (GPIO28/29) at the moment of power-on (the case has to be opened).
- **Storage is eMMC.** The public tool actions-adfu cannot reach this eMMC as is. The leopard loader in the public SDK has
  a read command (rs), so a read-only dump tool should be possible.
- **Device-specific data**: the Bluetooth MAC can also be found from the app or the QR code, but calibration values,
  pairing keys and the recovery partition can only be kept by dumping them. If the MAC is lost, a random MAC is written by
  itself at the next boot.
- **How the OS is delivered**: there is no way to place a file over USB, and no `AT+WRX=ota`. The only delivery is an
  update over Bluetooth (WearPro). The watch does not compare version numbers; it checks the board name. Limiting what is
  written to TEMP only is the safe choice.
- **More AT commands not to use**: partUpan / mergeUpan (they wipe storage), nvram (can erase the MAC, depending on use),
  dump (crashes on purpose), jtag.

## Recovery preparation tools (made 2026-12-11, not used on the watch)
All are in `app/inwatch/recovery/` and `app/inwatch/fwpatch/`. Each was checked only with a simulated setup and tests,
and none has ever been connected to the watch.
- **`recovery/adfu_ro/` (read-only dump tool)**: reads the eMMC from a watch in repair mode. It can only send the commands
  needed for reading; write and erase commands can be neither built nor sent (checked once more just before sending).
  It reads each block several times and also detects the bug where an old buffer is returned (the loader's `rs` ignores
  read failures). Using it on the real watch needs both `--real` and the approval flag for that stage (G4/G5). 87 tests.
- **`recovery/host/` (Mac-side helpers)**: `adfu_wait.py` watches for repair mode to appear; `at_safe.py` sends only 5 set
  AT commands, by exact match; `adfu_on_cdc.py` enters repair mode right after boot; `g3_roundtrip.sh` is the round-trip
  procedure (by default it only shows the steps). The watch matches AT commands by prefix, so this side uses exact match.
  105 tests.
- **`recovery/restore_plan/` (write-back plan, display only)**: builds a table of "what to write back where" from only
  your own dumped data and the partition table inside it. It has no communication features. nvram, the boot part and the
  recovery partition are left out of the plan unless asked for specially. It can read the dump tool's record files as is.
  36 tests.
- **`recovery/romstub/` (backup read method)**: a small 588-byte program that reads the eMMC using only ROM functions, for
  when the loader does not work well. The public BROM was run in an emulator, and the program was confirmed to return to
  the ROM correctly (28/28).
- **TEMP-only update files**: `fwpatch/build.sh` makes 2 update files containing only the OS itself (TEMP): one to undo
  and one modified. The verifier checks that the contents are right, and 20 kinds of deliberately broken files are
  correctly rejected. The about 50 MB of images and fonts are not rewritten. Whether the watch really accepts them is not
  confirmed (rehearsal G8 is needed).
- **A newly found caution**: the standard App Store app loads `@system.test` internally. On the modified OS, opening the
  App Store screen runs the added part's setup (it only creates a JS object). It is confirmed that this does not run at boot.
- **Where the UART0 pins are**: no public teardown photos or FCC internal photos were found (the position is still
  unknown). Only the steps to find out are prepared.

## Making undo easier: one version number lower (2026-12-11)
- WearPro asks the vendor's server for "the latest version for product number 88216" (the answer is V1.77.1), and if the
  watch's version is older, it suggests an update. The request does not include the watch's version; WearPro does the comparing.
- The watch's version string appears only once in the OS (`1.77.1.88216R`). The "1.77.1" shown in WearPro is the start of this string.
- In the modified build this was changed to `1.77.0.88216R` (just 1 byte. The product number 88216 is not changed;
  changing it makes the watch reset its settings). WearPro should then suggest the official V1.77.1 to a watch with the
  modified build as a normal update, and installing it brings back the original OS (this assumes the modified build boots
  and connects to WearPro).
- The watch's own update process does not compare versions (confirmed), so this change only affects WearPro's decision.
  The details of how WearPro (iPhone version) compares are not confirmed; this will be known when the modified build is
  first installed.

## G3: repair mode round trip (2026-12-12, succeeded on the real watch)
- The watch was put into repair mode (the ROM's USB write mode), the public read loader was placed in RAM, and a reset
  command brought it back to normal mode. Storage was not touched (the tool cannot send commands to storage).
- Found: when connected to a Mac, repair mode does not end by itself (once USB setup is done, the ROM's timeout stops). So
  instead of "enter and wait", the watch must be reset explicitly through the loader.
- This watch's ROM ran the public loader as is. Next: initializing the eMMC and reading the 32 KB partition table (G4).

## G4: reading the watch's storage (eMMC) (2026-12-12, succeeded on the real watch)
- The 1st try failed. The cause was that the public loader only tries fixed wiring (pins) and does not try this watch's
  wiring (pins 0-7) (found in the code).
- Only the loader placed in RAM was patched in 8 bytes (the file itself is not changed) so it would use this watch's
  wiring. The 2nd try succeeded: the partition table was read twice and matched, and the checksum was as expected.
- Found: the build stamp right after the partition table was still the factory one (2025-09-15) on the watch. Official
  updates do not rewrite this area.
- Next: a full backup of the first 4.5 MB of storage (boot program, OS itself, settings) (G5).

## G5: full backup of the first 4.5 MB of storage (2026-12-12, succeeded on the real watch)
- The boot program, partition table, recovery program, OS itself and settings area were each read twice and matched
  (about 12 s).
- The boot program and the OS itself did not differ by a single byte from the contents of the official update file.
- This watch has no backup boot program and no backup partition table (erased state). Recovery that relies on backups is
  not possible, so this backup is the last resort.
- The backup contains secrets such as pairing keys, so it is not published.

## G6 / G6b: writing from repair mode (2026-12-12, succeeded on the real watch)
- Tested on 1 block (16 KB) of the run-log area at the end of storage. First the same contents were written back (G6),
  then a test pattern was written, checked by reading back, and restored (G6b).
- The writes reached only the intended place, and no other important area changed by a single byte (checked by comparing
  the first 4.5 MB before and after writing).
- This proves on the real watch that, even if the OS stops booting, a backup can be written back from repair mode.

> The "recovery preparation" in this chapter is the record from that time (2026-12-11). The results on the real watch (G3-G6b) are summarized in [13_recovery](13_recovery.md).
