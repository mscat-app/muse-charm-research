# inwatch: the Muse relay running inside the DT Ultra 4 Pro watch

The goal is for the watch to talk to the real Muse (Meta) **by itself**, with no Mac and no cloud
relay. The DT NO.1 DT Ultra 4 Pro runs fw 1.77.1 C191 D2 on an Actions ATS3085S (Cortex-M33), with
Zephyr and Glyphix (QuickJS 2021-03-27, no BigInt).

The watch speaks the Muse Gadgets SDK internet-gadget protocol directly:

1. HTTPS `fetch_vms` / token refresh through `@system.fetch`.
2. A WebSocket to `wss://<noise_host>/v1/noise?vm_id=…`, with `Authorization: Bearer` on the upgrade.
3. Noise_XX_25519_AESGCM_SHA256 over that socket, carrying the SDK's framing, envelopes, control
   stream, chat and TTS.

Stock firmware has no JS WebSocket and no fast crypto. A small firmware patch adds both to the
empty `system.test` JS module.

**Status (2026-12-11): built and verified offline. Nothing has been written to the watch.** No
serial port, USB disk, AT command or flashing tool was used. Flashing is gated on the probe and the
recovery work in **`fwpatch/RECOVERY.md`** (read it before anything is written to a watch).

## Architecture

```
 watch app (Glyphix JS)                                  iPhone (WearPro, MAS link)       Muse cloud
 ┌───────────────────────────────────────────────┐
 │ museDirect (inwatch/js, dist/musedirect.js)   │  @system.fetch ──── HTTPS proxy ─────▶ api: fetch_vms,
 │  muse_api  fetch_vms / refresh / storage      │                                        device_token/refresh
 │  link      Noise_XX initiator, framing,       │
 │            envelopes, link.register,          │  gxws.open/send/poll                   wss://<noise_host>
 │            chat/stream, chat/subscribe, TTS   │ ─────────▶ MasWebsocketClient ── mas_websocket_* RPC ──▶ /v1/noise
 │  crypto    createAutoCryptoProvider:          │            (native, dormant in   (UNPROVEN: does WearPro
 │            native x25519/aesgcm/random        │             stock fw)             implement these?)
 │            if present + self-test OK, else JS │
 │  tts       @system.file + @system.media (MP3) │
 └──────────────┬────────────────────────────────┘
                │ require('@system.test')
 ┌──────────────▼────────────────────────────────┐
 │ patched firmware (inwatch/fwpatch)            │
 │  system.test.require -> blob @0x102dee80:     │
 │   src/gxws.c  open/send/close/poll/pending/   │
 │               free (event queue, PRIMASK)     │
 │   native/crypto_bind.c x25519, aesgcmSeal/    │
 │               aesgcmOpen, random (HW TRNG)    │
 └───────────────────────────────────────────────┘
```

**Trust assumption.** TLS for every `https://`/`wss://` request ends **on the phone** (WearPro
carries `@system.fetch` and the sockets), so the phone app sees the bearer tokens, the refresh token
and the vm_token. Noise runs end to end between the watch and the Muse VM, so the phone sees only
ciphertext after the upgrade, **but** the SDK does not pin the responder's static key, and neither
does museDirect by default: a phone app holding the vm_token could play the VM. `config.pinRemoteStatic`
refuses any other VM key after message 2, before message 3 and `link.register`; there is no trusted
source for that key yet (TOFU or a future attestation). Details in `js/README.md`.

## Folders

| folder | what | README |
|---|---|---|
| `js/` | `museDirect`: the relay in QuickJS-2021-compatible JS, with unit, QuickJS and emulator tests, plus the bundler | `js/README.md` |
| `native/` | freestanding C: X25519, AES-256-GCM and the TRNG binding for the firmware blob (CC0), with host, differential and M33-emulation tests | `native/README.md` |
| `fwpatch/` | the patch builder, the independent validator, blob emulation, validator negative tests, the rollback package, and the `@system.test` user scan | `fwpatch/README.md`, `fwpatch/RECOVERY.md` |
| `tools/` | `requirements.txt` (pyelftools, capstone, unicorn) and `setup_venv.sh`, which creates `inwatch/.venv` used by both `build.sh` scripts | — |
| `../../firmware/patched/` (outside `muse-app`) | **vendor-derived output**: `ota_C191_D2_V1_77_1_gxws_crypto.bin`, `ota_C191_D2_V1_77_1_stock_rollback_4part.bin`, their reports, and `work/` with the unpacked layers | — |

Vendor files and keys are never copied into `muse-app`. The stock OTA
(`firmware/ota_C191_D2_V1_77_1.bin`) is only read.

## Building the patched OTA

```sh
tools/setup_venv.sh            # once: inwatch/.venv (pip install -r tools/requirements.txt)
                               # offline: tools/setup_venv.sh --from-venv <existing venv>...
cd fwpatch && ./build.sh
```

The script runs these steps:

1. Unpacks the stock OTA and proves that every repack step is byte-exact.
2. Re-checks all 29 firmware addresses, the TRNG HAL body and its register literals.
3. Compiles `gxws.c` + `crypto_bind.c` into one reproducible 9,256-byte blob.
4. Patches `app.bin`: the 4-byte `system.test` pointer, the appended blob and the ACTH checksums.
5. Rebuilds inner AOTA -> TEMP (LZMA chunks) -> outer OTA. BOOT and SYS_PARAM are left out, so
   the bootloader and partition table are never rewritten.
6. Runs the independent validator (61/61), the emulation of the final blob (36/36) and the
   validator negative tests (9 cases: 8 rejected, 1 accepted).
7. Builds the stock-content **rollback package** with the same 4 partitions and validates it
   (`--rollback`, 31/31).

Outputs: `firmware/patched/ota_C191_D2_V1_77_1_gxws_crypto.bin` (sha256 `d3b77959…0a8dd3b87`) and
`firmware/patched/ota_C191_D2_V1_77_1_stock_rollback_4part.bin` (sha256 `a2e9398a…bdd6ea1878`).

To rebuild after changing `native/` or `fwpatch/src/gxws.c`, run `./build.sh` again. The blob
address 0x102dee80 is fixed (the end of the stock app.bin), and 52 KB stay free in fw0_sys.

## How the watch app will use museDirect

The main watch app (`muse-app/src`, integrated later by the main session) bundles
`js/dist/musedirect.js`:

```js
import museDirect from './musedirect.js'
import fetch from '@system.fetch'
import storage from '@system.storage'
import file from '@system.file'
import media from '@system.media'
// Do NOT require('@system.test') at top level: museDirect loads it lazily, behind its kill switch.
museDirect.init({ platform: { fetch, storage, file, media,
  loadNative: () => require('@system.test'),          // patched: gxws + crypto; stock: {}
  onIdentityUnsaved: (ident) => showRecoveryUi(ident) } })   // rotated tokens storage could not keep
museDirect.status()
// { transport:'gxws', crypto:'native+js', rng:'trng', crypto_native:{x25519:'ok', aesgcm:'ok', trng:'ok', version:'gxcrypto-0.1'}, ... }
museDirect.setup({ access_token, refresh_token, node_id })   // once, from pairing; rotated tokens persist in storage
const r = await museDirect.ask({ text: 'こんにちは' })        // or { wav: ArrayBuffer } from the mic
showText(r.text)
await museDirect.play(r.mp3)                                  // writes internal://files/muse_reply.mp3 and plays it
```

What museDirect does with that platform:

* **Transport:** `gxws` when `system.test` has `open`/`poll`, otherwise `@system.websocketfactory`
  (emulator and newer runtimes). With neither, `ask()` rejects with "no WebSocket transport available".
* **Crypto:** each native primitive is used only after it passes a known-answer self-test. On stock
  firmware everything is JS, and the RNG is `fallback-weak`: museDirect then **refuses to connect**
  to the real Muse unless `config.allowWeakRng` is set.
* **Kill switch:** loading `@system.test`, the native crypto self-test and the first gxws socket are
  guarded stages. A persisted counter goes up before each and back down after; after 2 crashes or
  reboots inside one, it is skipped for good (pure JS, websocketfactory). `resetNativeGuard()`
  re-enables it. See `fwpatch/RECOVERY.md` section 4.
* **Errors:** turns are serialised and bounded by `turnTimeoutMs` (refresh, `fetch_vms` and every
  link stage included). A failed turn closes the session; a session idle for 20 s is probed
  (`GET /api/gadget/me`) before reuse. A revoked refresh token sets `status().revoked`.
* **Identity:** `User-Agent: musegadget/0.1.0 (DT Ultra 4 Pro; Glyphix armv8m) QuickJS/2021-03-27`
  on REST and on the WebSocket upgrade; `link.register` version `0.1.0`.

The app should show these states:

* not paired;
* revoked;
* `transport` missing, meaning stock firmware with no socket;
* `crypto_native` failures;
* `native_guard` tripped stages, `rng_weak_refused`, `identity_unsaved`.

## What is proven (offline, 2026-12-11)

* **Protocol, in JS (91 Node unit tests, 24/24 on QuickJS 2021 without BigInt):**
  * Byte-exact against the SDK's Noise_XX transcript vectors and the cloud project's wire vectors.
  * 35 ported SDK `muse_turn` tests.
  * A full in-process `ask` over mocked gxws and websocketfactory.
  * Review fixes (`resilience.test.mjs`, 15 tests): half-open reconnect, idle probe, deadline-bounded
    connect, weak-RNG refusal, the kill switch for all three stages, unsaved rotated tokens, redacted
    link logs, the gxws two-phase drain and free grace, 3 X25519 in the msg2 -> msg3 window, the pin.
  * Automatic native/JS choice, tested against a native mock **backed by node:crypto**:
    * The transcript is byte-exact through it.
    * It agrees with pure JS on 200 random cases.
    * Broken primitives are rejected by the self-test and replaced by JS.
    * Stock or gxws-only modules give `js`.
* **Glyphix emulator, end to end** (watch-js item, earlier today, against the SDK-based fake Muse;
  **not re-run after the review fixes**, because only that item may start the emulator):
  * token refresh, handshake, `link.register`, chat and subscribe;
  * the TTS MP3 arrives byte-identical and plays;
  * the second turn reuses the session.
* **Native crypto:**
  * RFC 7748, including 1,000,000 iterations.
  * FIPS-197 and the GCM spec cases.
  * SDK Noise vectors replayed with the native code.
  * 12,054/12,054 differential matches against OpenSSL.
  * Binding glue against a mock firmware.
  * The linked blob on a Cortex-M33 model: X25519 takes about 1.72 M instructions (est. 20-30 ms
    at 96 MHz), and the traces are constant-time.
  * The TRNG HAL is identified from vendor log strings. The blob repeats its register sequence with
    a bounded ready wait (a never-ready TRNG gives `null` after 200,000 polls, emulated).
* **Patched OTA:**
  * Every repack step is byte-exact on stock.
  * The validator, which shares no code with the builder, checks the CRC32 chain, the sum32
    header model, sizes against the partition table, and LZMA/XZ integrity.
  * The patched app differs from stock only in the intended 13 bytes (header + pointer) plus the
    appended blob.
  * The blob's outgoing references are exactly the 24 allow-listed firmware entry points, and the
    only peripheral addresses it builds are the three TRNG registers.
  * The final blob, taken out of the OTA, runs correctly on the M33 model with those entry points
    emulated: the JS object, the socket lifecycle and event queue, bogus handles rejected without a
    memory access, events after `free()` dropped, and the crypto vectors.
  * The validator rejects 8 kinds of broken image.
  * The rollback package holds only stock bytes in the same 4-partition layout (31/31).
* **MPU:** the blob's address range is mapped read-only executable.

## What is NOT proven

* **WearPro WebSocket support (the gating unknown).** The watch side is complete. Whether WearPro
  for iOS (MAS server 2006008) implements the phone-side RPCs `mas_websocket_connect` / `_send` /
  `_close` and pushes socket events back cannot be learned from the watch image. If it does not, the
  patched socket fails with event 3 "mas rpc exec failed", and the fallback is a phone-side
  `@system.server` plugin (design section 3).
* **ADFU re-entry.** A checksum error fails safe: mbrec refuses to run the app. A runtime crash
  loop is different (the kill switch and the staged first use in `fwpatch/RECOVERY.md` exist to
  prevent one). Recovery would then need ADFU (mask-ROM USB download), and how to enter it on
  a sealed unit whose app no longer runs is not established. AT and USB entry assume a working app;
  any button combo or test pad is unknown.
* **nvram.** A full ADFU re-flash would erase the partitions that are not in the OTA: nvram_fa x2
  and nvram_us, holding the BT MAC and factory calibration, plus fw0_rec. The available tools
  (actions-adfu) cannot read flash back, so there is no way yet to back these up.
* **OTA front-end acceptance.** It is unknown whether the watch's updater accepts this package
  (or the rollback package): 4 partitions, an unchanged version string, and a WearPro mock OTA that
  is documented only for rooted Android (the user has an iPhone) or a USB-drop `/1:/ota.bin`.
* **fw0_rec's TEMP handling.** The inner AOTA that recovery expands grows by 0x2400 bytes
  (0x2ee400 -> 0x2f0800; stock was already 0x400 over the fw0_sys size, the patch is 0x2800 over).
  Recovery code is not in the OTA, so a size limit there cannot be checked.
* **Storage persistence.** Whether `@system.storage` writes survive a crash or reboot (the kill
  switch and the rotated-token save rely on it) is unverified on the watch.
* **Firmware contracts on real hardware.** The JsValue ABI, the Signal executor and slot guard,
  MasWebsocketClient vtable semantics, gxws event codes 0/1 (open/message, inferred) and the TRNG
  are reverse-engineered and emulated, never executed on the watch.
* **Blocking RPCs.** connect, send and close block the JS thread for up to one MAS RPC timeout (5 s).
  Whether MAS RPC responses arrive off the JS event loop (otherwise deadlock) is unverified.
* **Timing and memory on the watch.** The CPU clock is unknown (DVFS). Native handshake time,
  heap use and UI responsiveness have not been measured on the device.
* **The real Muse backend and production TLS** have never been contacted. All tests used a local
  fake with synthetic tokens.
* **TRNG entropy quality** is unknown. Its bytes only seed an HMAC-DRBG.
* **The idle probe** (`GET /api/gadget/me` on the gadget service) is answered by the fake VM; the
  real backend's answer is unverified (no answer only costs a reconnect).

## Gating probe: must run before any flashing

**Result (2026-12-11, stock fw 1.77.1, WearPro iOS): PASSED.** `probe_rpc` ran three times. The control
name always answered `{"code":0,"msg":"success","data":""}`. `mas_websocket_connect` and `_close`
answered data `{U\x06resultU\x00}` (UBJSON `{"result":0}`), and `_send` answered `{"result":<int8, negative>}`
(no open socket). Each call took 100-200 ms. Right after connect, the watch log shows `mas.msg: not find receive`
on the MAS thread: the phone pushed a socket event back and no receiver was registered (the probe does
not register one; MasWebsocketClient does). `start_js_plugin` answered `msg:""`, which differs from the
control. Logs: `backup/probe_20261211_1702/` (personal, not exported).

**Stage 2 (same day): reach test, not decidable without native code.** `probe_rpc` (stage-2 version; stage 1 is
kept as `probe_rpc/stage1_index.ux`) asked for `ws://<Mac>:8767/...` with `socket_id '<pkg>/wsa'` and a
`messageChannel.on('wsa')` listener, while `probe_rpc/ws_echo_server.py` listened on the Mac. Nothing reached
the Mac. The phone's push after connect went to an **empty** receiver name. So the phone reads `url` /
`socket_id` at the top level of the MAS map, as the native client sends them, and cannot see them inside
`@system.rpc`'s `{appId, params:"<json>"}` wrapper. The end-to-end socket test therefore needs the native
caller (patched firmware, staged lab app per `fwpatch/RECOVERY.md`).

This is a zero-flash test. It needs the user's explicit go-ahead to install a small test app
through the normal app path on **stock** firmware. It decides whether the native-socket design can
work at all.

1. **Probe app.** A JS app calls `@system.rpc` `exec` once for each name below, with
   `timeout: 5000` and the same params object, for example
   `{ url: 'wss://example.invalid/v1/noise', header: '', max_message_size: 1024, socket_id: 'probe0' }`:
   * `mas_websocket_connect`
   * `mas_websocket_send`
   * `mas_websocket_close`
   * `start_js_plugin`
   * the control `zz_probe_no_such_service`

   It logs `[probe] <name> start/done/fail <code>` around each call, one call at a time. About
   `@system.rpc`:
   * `exec` reads `name`, `params` and `timeout` (default 10 s). It sends `{appId, params: <JSON
     string>}` to the phone through `mas_rpc_svc_exec`, with a 0x5000-byte reply buffer.
   * It completes asynchronously (inferred from its job object). Confirm the callback/promise shape
     in the emulator first.
2. **Run it** with the watch connected to WearPro. Note the wall-clock time of each call.
3. **Pull the logs.** JS sees code -1 for *every* RPC failure: `mas_exec_rpc` overwrites the real
   error. The useful signal is only in the watch log. Copy `/1:/logs/glyphix.log` and `gx.log`
   from the watch's USB mass-storage disk. This is a read-only copy, the same way the 2026-12-11
   backup was made. Then look at the lines for each name:
   * `ERROR mas.rpc: masRpc service <name> receive response failed: -5` means a timeout or no
     answer. This exact form is already in today's log for `udbd_http_request`.
   * `send data failed:` or `mas_exec_rpc failed`
   * or no error at all (a reply arrived)
4. **Decide.**

| observation | meaning | next step |
|---|---|---|
| the `mas_websocket_*` names fail **exactly like** the bogus control (same error, same timing) | WearPro does not register them | **do not flash** this patch; go to the phone `server.jsc` byte-bridge fallback (probe `start_js_plugin` the same way) |
| the `mas_websocket_*` names get a reply or a *different* error (for example a fast application-level error) while the control times out | the services exist (our `{appId, params}` shape is not the native `{url, header, max_message_size, socket_id}`, so a reply does not mean a socket opened) | proceed to recovery readiness, then ask the user about flashing |
| everything, the control included, behaves the same and it is unclear | inconclusive | static analysis of the WearPro app, or a second probe with other payloads; still no flashing |

Order before any flash, each step only with the user's explicit confirmation:

1. The gating probe says the services exist.
2. Recovery readiness (`fwpatch/RECOVERY.md` section 1):
   * the `/1:` backup and the nvram policy;
   * the rollback package built and validated, and the version rule (never bump the patch alone);
   * an ADFU entry procedure that works on this unit;
   * a stock `.fw` assembled from the public Actions loader;
   * an nvram capture or a plan to spare it.
3. Re-run `fwpatch/build.sh`, which must end with `== all done` (validator 61/61, rollback 31/31).
4. Apply the OTA through the least destructive path.
5. First use only through the staged lab app (`fwpatch/RECOVERY.md` section 4), never at boot.

Keep the stock OTA and the rollback package as the way back.

## Tests (how to run everything)

```sh
tools/setup_venv.sh                                                              # once (Python tools)
cd js && node tools/bundle.mjs && node --test --test-timeout=120000 test/unit/   # 91/91
cd js && test/qjs/build_qjs.sh && node test/qjs/run_qjs.mjs                      # 24/24 (QuickJS 2021) + 24/24 (qjs)
cd js && node test/e2e/run_e2e.mjs --second-turn                                 # Glyphix emulator (watch-js item only)
cd native && ./build.sh [--million]                                             # all native suites
cd fwpatch && ./build.sh                                                        # patched OTA + validator + emulation + negative tests + rollback
```
