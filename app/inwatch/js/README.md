# inwatch/js: the Muse relay running inside the watch (Glyphix JS)

`museDirect` lets the DT Ultra 4 Pro watch talk to its Muse VM by itself. It does
not need the Mac or the cloud relay. It speaks the Muse Gadgets SDK
internet-gadget protocol: HTTPS `fetch_vms`/token refresh, a WebSocket to
`/v1/noise`, Noise_XX_25519_AESGCM_SHA256, NoiseTransportFrame chunking, the
ServiceRequest/ServiceFrame envelopes, the gadget control stream
(`link.register`, and every `link.invoke` is refused), `/chat/stream`,
`/chat/subscribe` NDJSON and the TTS MP3 stream. The code is a port of the cloud
relay (`muse-app/cloud/src`) to QuickJS 2021 (no BigInt, no TextEncoder, no
WebCrypto, no Node APIs). Crypto goes through a provider interface: pure JS
(`noisecrypto.js`, time-sliced X25519), or native functions (`inwatch/native`
crypto_bind, linked onto `system.test` by `inwatch/fwpatch`) when the patched
firmware has them.

**Automatic crypto choice** (`createAutoCryptoProvider` in `crypto_provider.js`,
used by `createMuseDirect`):
* museDirect looks at `platform.nativeCrypto`, or failing that `platform.gxws`
  (`require('@system.test')`).
* For each native primitive it runs a known-answer self-test at start-up:
  * X25519: RFC 7748, and the low-order point must be rejected.
  * AES-256-GCM: GCM test cases 16 and 13. A tampered tag must be rejected, and an empty
    plaintext must come back as `0`.
  * TRNG: two 32-byte draws that are not stuck.
* Each primitive that passes is used natively. Anything missing or failing uses the pure-JS code.
* On stock firmware (`system.test` is `{}`) or a gxws-only build, everything is JS.
* `status()` reports `crypto` (`js` / `native+js`), `rng` (`trng` / `fallback-weak`) and
  `crypto_native` (the per-primitive self-test result).

```js
import museDirect from './musedirect.js'      // or dist/musedirect.iife.js -> MuseDirectLib
museDirect.init({ platform: { fetch, storage, file, media, websocketfactory,
  loadNative: () => require('@system.test'),          // lazy: called once, guarded by the kill switch
  onIdentityUnsaved: (ident) => { /* show a recovery UI; never log ident */ } } })
museDirect.setup({ access_token, refresh_token, node_id, access_token_saved_at })  // from pairing
const r = await museDirect.ask({ text: 'こんにちは' })   // or { wav: ArrayBuffer }
// r = { heard, text, mp3: ArrayBuffer|null, ms, timing:{handshake_ms,...} }
await museDirect.play(r.mp3)                           // @system.file + @system.media
museDirect.status()
```

## Safety behaviour (review fixes, 2026-12-11)

* **Native kill switch** (`nativeGuard`, default on; `maxNativeFailures` 2; storage key
  `museDirect.nativeGuard`). The stages `load` (`platform.loadNative`), `crypto` (self-test) and
  `gxws` (first socket until `link.open` settles) each bump a persisted counter before the native
  call and reset it after. A crash or reboot inside native code leaves it up; after 2, that stage is
  skipped (pure JS, websocketfactory). `config.native: "off"` skips native code entirely.
  `status().native_guard` / `native_notes` show the state; `resetNativeGuard()` clears it.
  Pass `loadNative` instead of importing `@system.test` at top level. See `../fwpatch/RECOVERY.md`.
* **Weak RNG refused.** Without a working TRNG, `connect()` throws unless `config.allowWeakRng` or a
  loopback `config.test` is set, and a WARNING is logged once at init (`status().rng_weak_refused`).
  With a TRNG, cheap timing jitter is still mixed into the DRBG.
* **Dead sessions are dropped.** A failed turn closes the Muse session, so the next turn reconnects.
  A session idle for `probeIdleMs` (20 s) is probed before reuse with `GET /api/gadget/me` on the
  gadget service (`probeTimeoutMs` 5 s); no answer -> close and reconnect.
* **Deadlines.** Token refresh, `fetch_vms` and every stage of `link.open` (connect
  `openTimeoutMs` 20 s, handshake, register) are capped by what is left of the turn deadline.
* **Rotated tokens are verified.** After a refresh the identity is saved, read back and compared.
  On failure it stays in memory (`status().identity_unsaved`), is handed once to
  `platform.onIdentityUnsaved`, and the save is retried on the next connect. It is never logged.
* **No tokens in logs.** Link errors go through `safeError` (`src/redact.js`); the lab app prints a
  sha256 of the saved refresh token instead of the token.
* **Identity on the wire:** `User-Agent: musegadget/0.1.0 (DT Ultra 4 Pro; Glyphix armv8m)
  QuickJS/2021-03-27` on REST calls and on the WebSocket upgrade (websocketfactory header, gxws header
  lines); `link.register` reports version `0.1.0` (`SDK_VERSION`). The exact SDK UA string is not
  known for this device class; the format follows the SDK's `musegadget/<ver>`.
* **Handshake cost:** the static key is generated right after msg1 is sent (`prepareStatic()`), while
  the responder works, so the msg2 -> msg3 window holds 3 X25519 (the ee, se and es DH computations) instead of 4. The
  initiator does 5 X25519 in total (2 key generations + 3 DH).
* **gxws flow control:** `maxMessageSize` 66 KiB (the native queue holds 200 KiB, so at least 3 full
  messages), and a two-phase drain: native events are moved into a JS array first, then decrypted,
  with per-tick budgets. `free()` runs 500 ms after the close/error event.

### Trust assumption: the phone and the relay

* `@system.fetch` and `@system.websocketfactory`/gxws are carried by the phone app (WearPro MAS).
  TLS for `https://`/`wss://` therefore terminates **on the phone**: the phone app sees the bearer
  tokens, the refresh token and the WebSocket upgrade. This is a property of the platform; the watch
  has no TLS stack of its own that JS could use.
* Inside the WebSocket, Noise_XX does not authenticate the responder by default: the SDK does not
  pin the VM's static key, and neither does museDirect unless told to. So whoever terminates the
  WebSocket and holds the vm_token (the phone app could) could act as the responder and read the
  conversation.
* `config.pinRemoteStatic` (hex of the VM's Noise static key) closes that gap: a responder with any
  other key is refused right after message 2, before our static key (message 3) or `link.register`
  goes out (`resilience.test.mjs`). The open problem is getting the right key: the backend does not
  publish it, and learning it on first use (TOFU, stored next to the identity) trusts that first
  connection. An attestation of the VM key would be the stronger option; none exists in the SDK.
  Until a key is pinned, treat the phone app as trusted with the tokens and the conversation.

## Layout

| path | what |
|---|---|
| `src/` | ES modules: `muse_direct.js` (top level), `link.js`, `transport.js`, `framing.js`, `envelope.js`, `proto.js` (64-bit varints as `{hi,lo}`), `noise.js`, `crypto_provider.js`, `noisecrypto.js`, `random.js`, `muse_api.js`, `muse_turn.js`/`converse.js`/`audio.js` (copied from cloud), `ws_adapters.js`, `tts.js`, `bytes.js`, `index.js` |
| `tools/bundle.mjs` | dependency-free bundler: `dist/musedirect.js` (ESM) and `dist/musedirect.iife.js` (script, `var MuseDirectLib`) |
| `test/unit/` | `node --test` suites |
| `test/qjs/` | QuickJS 2021-03-27 host (`harness.c`, built without BigInt, with heap tracking) and the runner |
| `test/e2e/` | `fake_muse.py` (copied from cloud; it uses the SDK's own Python Noise responder and codecs) and the emulator driver |
| `lab/app` | emulator lab app `com.museling.inwatchlab` (`src/app.js` is generated by the e2e driver) |
| `lab/probe`, `lab/ctxprobe` | emulator probes of the platform APIs (websocketfactory, fetch, file, media, storage; applet context) |
| `lab/run_emu.sh` | builds an app with `gx build` and runs `glyphix-emu`. It kills only the emulator it started |

## Running the tests

```sh
node tools/bundle.mjs
node --test --test-timeout=120000 test/unit/         # 91 tests (resilience.test.mjs: 15)
test/qjs/build_qjs.sh && node test/qjs/run_qjs.mjs     # QuickJS 2021 (no BigInt) + stock qjs
node test/e2e/run_e2e.mjs [--second-turn] [--slice N]  # Glyphix emulator end to end
```

`build_qjs.sh` needs the QuickJS 2021-03-27 source tree (`QJS2021_SRC`); its default still points
at the earlier run's scratchpad download, which a reboot can delete. Unpack the upstream
`quickjs-2021-03-27` tarball somewhere durable and set `QJS2021_SRC` if it is gone.

The e2e driver needs the Glyphix toolchain (`GX_BIN`), a Python that has
`websockets` (`MUSE_PY`, default `../../../venv-gadget/bin/python`), the SDK's
`linux/src` (`MUSE_SDK_SRC`) and `lame`. `run_emu.sh` builds the emulator image
skeleton from `IMG_TEMPLATE`, an earlier `gx` image. Everything binds to
127.0.0.1, and all tokens are synthetic. `museDirect` takes `config.test =
{apiBase, noiseBase}` only for http/ws URLs on loopback or a private LAN.

## What is proven (2026-12-11)

* **Byte-exact against the SDK.** Pure-JS and native-shaped providers reproduce
  both cases of the SDK's `device_handshake_transcript_v1.json`: msg1, msg2
  payload, msg3, h1, h2, the final hash and both transport checks. The cloud
  project's `sdk_wire_vectors.json` also matches: envelopes, framing with
  extreme int64 chunk ids (no BigInt), transport ciphertexts and control
  messages. `muse_turn` passes the 35 ported SDK tests.
* **Runs on QuickJS 2021-03-27 without BigInt**, the watch's engine version (24/24 checks, also
  24/24 on stock qjs). Vectors and a full in-process `ask` pass over the mocked websocketfactory
  and the mocked gxws.
  Pure-JS handshake (synchronous engine time, initiator 5 X25519): about 45 ms on the Mac.
* **Glyphix emulator, end to end** (`glyphix-emu`, gx 0.11). The lab app runs
  `museDirect.ask({text:'こんにちは'})` through `@system.fetch` and
  `@system.websocketfactory` against `fake_muse.py`, with these results:
  * The stale access token gets a 401. The watch then refreshes, persists the
    rotated tokens to `@system.storage`, and `fetch_vms` succeeds.
  * The watch completes the Noise handshake with the SDK responder and sends
    `link.register`, `/chat/stream` and `/chat/subscribe`.
  * The reply text arrives. The TTS MP3 (14,688 B) is **byte-identical** to the
    fake's file.
  * The MP3 is written to `internal://files/` and **plays** through
    `createAudioPlayer` (onplay with duration 2.448 s, then onended).
  * A second turn reuses the Noise session.
* **Measured in the emulator:**
  * Handshake with the default `x25519Slice` 16 (X25519 split into setTimeout
    slices so the UI keeps running): 2.0 s, of which the fake's side measures 1.6 s.
  * With slice 64: 0.67 s.
  * First turn total: 2.3 s. Second turn on the reused session: about 155 ms.
  * The emulator rounds every setTimeout to about 1.7 ms, which sets the cost of
    a small slice.
* **Heap** (tracking allocator in the QuickJS 2021 harness. The emulator gives
  JS no heap API, and its `--inspector` RPC did not answer, so these numbers do
  not come from the emulator):
  * Loading the bundle: about 0.6 MB in use (stock qjs `-d`: bytecode 313 KB, atoms 68 KB).
  * A client-only handshake: at most +19 KB.
  * A whole `ask` with a 8.6 KB MP3: +145 KB peak. A 200 KB MP3: +0.93 MB peak.
  * Both `ask` numbers include the in-process fake VM. They are upper bounds.
  * Emulator process RSS during the e2e run: 80 to 93 MB. This is a coarse
    figure for the whole emulator, not the JS heap.
* **Adapters:**
  * websocketfactory: follows what the probe saw. Binary data arrives as a
    SharedArrayBuffer (it is copied). `send` must get a whole ArrayBuffer,
    because a Uint8Array is dropped silently. The Authorization header is set
    on the upgrade.
  * gxws: built against the semantics in `../fwpatch/src/gxws.c` (poll queue,
    `dropped` overflow ends the session, `data` undefined for empty non-text
    events, free 500 ms after close/error, sends of at most 11,000 B) and
    unit-tested with a mock.
* **Native crypto:** the provider follows `inwatch/native/crypto_bind.c`'s JS
  contract (`x25519`, `aesgcmSeal`, `aesgcmOpen` returning `0` for an empty
  plaintext, `random(n)`). This is tested with a mock: TRNG bytes only seed the
  HMAC-DRBG, and the provider fails closed if the TRNG starts failing.
* **Automatic native/JS choice** (`test/unit/native_select.test.mjs`, 11 tests). The native side
  is a mock **backed by node:crypto (OpenSSL)**, `test/support/native_crypto_node.mjs`, which
  enforces the whole-ArrayBuffer contract. Results:
  * The SDK transcript is byte-exact through it.
  * It agrees with pure JS on 200 random X25519/GCM cases.
  * Stock (`{}`) and gxws-only modules give `js`.
  * A wrong X25519 or a GCM that accepts bad tags is rejected by the self-test and replaced by JS,
    per primitive.
  * A null or stuck TRNG is not trusted.
  * A full `ask()` runs over the mocked gxws with the crypto on the same `system.test` object
    (`native+js`, `trng`), and over websocketfactory with `platform.nativeCrypto`.
  * The QuickJS 2021 run repeats the selection checks with a JS-backed mock (24/24).
* Platform quirk found: `glyphix-emu` has a stdin console and quits on EOF.
  `run_emu.sh` keeps a FIFO open for it.

## What is NOT proven

* Nothing ran on the real watch. Nothing was written to the watch (this run
  only built and verified). On-watch timings and memory are unknown. Pure-JS
  X25519 on the Cortex-M33 is expected to take seconds, so use the native
  binding when it is available.
* gxws is checked only against a mock. The binding's open/message event codes
  (0/1) are inferred. If no open event arrives, the adapter treats the socket
  as open after `assumeOpenAfterMs`. Whether the phone app (WearPro MAS)
  forwards WebSockets on a real watch is unknown.
* The real Muse backend was not contacted. Production endpoints come from the
  cloud relay and the SDK. Production TLS (`wss://`, `https://`) goes through
  the platform stack and was never exercised (the e2e is loopback http/ws only).
* Without a TRNG the random source is `fallback-weak`: timing jitter,
  `Math.random` and clocks mixed through SHA-256 into an HMAC-DRBG. This is not
  cryptographically strong, so `connect()` refuses it unless `allowWeakRng` is
  set (see Safety behaviour).
* Whether `@system.storage` writes survive a crash or a reboot on the watch is
  not verified. The kill switch and the rotated-token save depend on it.
* The idle probe assumes `GET /api/gadget/me` is answered on the gadget service
  (it is in the fake VM); against the real backend it is unverified. A probe
  that is not answered only costs a reconnect.
* The emulator's JS heap peak could not be read directly (see Heap above).
* The voice path (`ask({wav})`) was tested in-process, not in the emulator.
* The emulator end-to-end run (`run_e2e.mjs`) predates the automatic crypto choice and the
  2026-12-11 review fixes (probe, UA header, lab app hashing) and was not re-run (only the watch-js item may start the emulator). The lab app passes
  no `gxws`/`nativeCrypto`, so museDirect takes the same pure-JS path as before. The bundle in
  `dist/` was rebuilt, and the unit and QuickJS suites pass on it.
