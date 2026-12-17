# inwatch/native: native crypto for the firmware blob

Freestanding C (Thumb-2, Cortex-M33) that gives the Muse relay running inside the DT Ultra 4 Pro watch
(fw 1.77.1 C191 D2, Actions ATS3085S) **X25519**, **AES-256-GCM** and the **hardware TRNG** as
methods on the hijacked `system.test` JS object. It goes in the same blob as the WebSocket binding
(`../fwpatch/src/gxws.c`).

This is a build-and-verify item only. Nothing here touches the watch, a serial port or a flashing tool.
It creates no firmware image and does not read or copy any vendor key. `tools/trng_evidence.py` only
reads the decompressed vendor `app.bin` (default: `firmware/patched/work/stock/app.bin`, made by
`fwpatch/build.sh`). Python tools run from `inwatch/.venv` (`../tools/setup_venv.sh`).

## Files

| path | what |
|---|---|
| `src/x25519.c/.h` | RFC 7748 X25519. ref10 radix-2^25.5 field, constant-time ladder, ref10 inversion chain |
| `src/aesgcm.c/.h` | AES-256-GCM one-shot seal/open (96-bit nonce, 128-bit tag). The S-box is generated at run time on the stack; bitwise branch-free GHASH |
| `src/nc_types.h` | integer types and a wipe helper (no libc) |
| `crypto_bind.c/.h` | JS glue: `gxws_x25519`, `gxws_aesgcm_seal`, `gxws_aesgcm_open`, `gxws_trng`, `gxws_crypto_register`, `gxcrypto_module_init` |
| `build.sh` | runs every test below, then the M33 build, size report, emulation and bench |
| `test/test_vectors.c` | RFC 7748 (incl. 1k / 1M iterations with `--million`), FIPS-197, GCM spec AES-256 cases 13-16, tamper and in-place tests |
| `test/noise_replay.py` | replays the SDK's `device_handshake_transcript_v1.json` with the native DH/AEAD (ctypes) |
| `test/diff_node.mjs` + `test/nc_cli.c` | differential test against node:crypto (OpenSSL) |
| `test/test_bind.c` | binding glue on the host against a mock JsValue / TRNG API |
| `test/bench_main.c` | M33 bench entry |
| `tools/emu_bind.py` | runs the **linked blob** on unicorn's Cortex-M33 model, with the 15 firmware functions emulated at their absolute addresses |
| `tools/bench_m33.py` | M33 instruction counts, cycle estimate, output check against the host build, constant-time trace check |
| `tools/trng_evidence.py` | re-derives and asserts the TRNG HAL identification on `app.bin` |
| `tools/xref.py` | finds literal or MOVW/MOVT references to an address in `app.bin` |
| `tools/minilink.py` | copy of the previous run's `bindings/scripts/minilink.py` (single-object static linker) |

## JS API (what the fw-tool links onto `system.test`)

`fwpatch/README.md` did not exist when this was written, so the default names are used. `../fwpatch` now links
this file into the final blob with option 1 below (`-DGXWS_WITH_CRYPTO`), and its validator and `emu_blob.py`
check the linked result inside the patched OTA.
`gxws_crypto_register(obj)` adds these to an existing object:

```
x25519(scalar:AB32, point:AB32)              -> AB32 | null   (null: bad args or all-zero result = low-order point)
aesgcmSeal(key:AB32, nonce:AB12, ad, pt:AB)  -> AB(pt+16)     (ciphertext || tag) | null
aesgcmOpen(key:AB32, nonce:AB12, ad, ct:AB)  -> AB(ct-16) | 0 (number 0 = success with EMPTY plaintext) | null (bad tag / args)
random(n: 1..4096)                           -> AB(n) raw TRNG bytes | null (TRNG continuous self-test failed)
cryptoVersion                                -> "gxcrypto-0.1"
```

* `ad` may be an ArrayBuffer, `null` or `undefined` (all mean empty AD). Every other argument must be a
  real `ArrayBuffer`. Pass `u8.buffer` only when `u8` covers the whole buffer. A non-ArrayBuffer object
  returns `null`, but the firmware's `JS_GetArrayBuffer` leaves a pending TypeError in the context.
* Noise nonce for AESGCM: 4 zero bytes followed by the 64-bit **big-endian** counter, formed in JS.
* The empty-plaintext case returns the number 0 so the code never asks the firmware allocator for a
  zero-length ArrayBuffer (its behaviour for size 0 is unknown).
* The watch-js `crypto_provider.js` already picks these names (`x25519`, `aesgcmSeal`, `aesgcmOpen`,
  `random`). Its `toU8(0)` turns the number 0 into an empty `Uint8Array`, and a `null` turns into
  `Uint8Array(0)`, which its TRNG probe rejects. **Recommendation for watch-js:** never use raw
  `random()` bytes as a key directly. Feed them into the HMAC-DRBG (`addEntropy`), as `random.js`
  already does. The TRNG's entropy rate is unknown.

ABI is the same as gxws.c (`bindings/PATCH_PLAN.md` section 2): `void fn(JsValue *sret, const JsCallContext *ctx)`.
`ctx` is `{vm@0, this@8, args@0x10, argc@0x14}`. A JsValue is `{u32 lo; s32 tag}` with tag 0 = int,
2 = null, 3 = undefined.

### Linking into the blob (two options)

1. **Unity build (simplest).** Put `#include "…/native/crypto_bind.c"` at the end of `gxws.c`, and call
   `gxws_crypto_register(ret);` in `gxws_module_init` after the `put_fn(...)` lines.
   Every identifier is prefixed `nc_`/`ncfw_`/`gxws_`. `build.sh` checks that `gxws.c` and
   `crypto_bind.c` compile as one translation unit.
2. **Separate blob.** Compile `crypto_bind.c` alone, as `build.sh` does. `minilink.py` links it at its
   own base, and gxws is linked with `--sym gxws_crypto_register=<addr>`. `gxcrypto_module_init` also
   works as a stand-alone `JsModule::Data.require` entry.

Constraints that both options meet: there are no undefined symbols, so no memcpy/memset/`__aeabi_*`
calls (`build.sh` fails otherwise), no `.data`/`.bss`, and no heap except the returned ArrayBuffers.
The blob holds absolute addresses for its strings, so it must be linked at its final base.

## Firmware entry points used (all Thumb addresses, app.bin sha1 fe1582d3…)

The 12 Glyphix API functions are the same sigmatched addresses gxws.c uses (newObject 0x102414ab,
setProperty 0x101c379d, JsValue(fn) 0x101c31e9, JsValue(String) 0x101c3181, ~JsValue 0x101c3285, toInt
0x101c3501, isObject 0x1024140d, arrayBuffer 0x101c396d, arrayBufferLength 0x101c3989, newArrayBuffer
0x101c3c89, String(const char*) 0x101e2ffd, ~String 0x101e301d). On top of those come the three TRNG
functions below. `tools/emu_bind.py` proves that the linked machine code calls exactly these 15
addresses and nothing else.

## TRNG: how it was identified (proven on this app.bin; `tools/trng_evidence.py` asserts all of it)

1. The vendor's own log strings name the functions. `"se_trng_init @@@ stus:%d"` (0x10289038) and
   `"hal_trng_get_generated_random_number stus:%d, seed1:%x, seed2:%x"` (0x1028905f) are referenced only
   from the Snake game's `randomFood()`. There, `bl 0x1009bf80` is followed by a log of its return value
   with the first string. Then `bl 0x1009bff4(r0=sp+0x18, r1=sp+0x1c)` is followed by a log of
   `stus=r0, seed1=[sp+0x18], seed2=[sp+0x1c]` with the second string, and `bl 0x1009bfa8` comes after.
   The 2048 game (`onRandNum`, string 0x10288e4d) does the same.
2. The function bodies match a TRNG:
   * `0x1009bff4` sets start bit 0 of ctrl register 0x40020400 and polls until bit 31 (ready) is set.
     It then reads 0x40020404 into `*r0` and 0x40020408 into `*r1`, clears start and returns 0.
     So it is `int hal_trng_get_generated_random_number(u32 *lo, u32 *hi)`, one 64-bit sample per call.
   * `0x1009bf80` (`se_trng_init`) enables peripheral clock 0x10 (0x1009b1a4, CMU_DEVCLKEN 0x40001004),
     pulses peripheral reset 0x10 (0x101e9c02), writes ctrl = 8 (enable) and returns 0.
   * `0x1009bfa8` (`se_trng_deinit`, name inferred) clears enable bit 3. It switches the clock off unless
     another crypto-engine block (0x40020000/0200/0600) is busy, in which case it returns -EAGAIN.
   * The clock and reset helpers are leaf functions that do a BASEPRI-locked register RMW. They do not
     sleep, so they can be called under a lock.
3. Census: there are exactly 9 call sites for each function. Every one is an `init -> get -> deinit`
   triple within 64 bytes: the games, a clock face, a BT-MAC generator (`0x10200ed8`), a BT 8-byte random
   wrapper (`0x101ef32e`, which is called 4x by `0x100b6888` to build 32 random bytes) and others.
   No function pointers to them exist.

`random(n)` does what the firmware's own callers do: one `init -> sample -> deinit` per 8 bytes. The
sample step is no longer a call to `hal_trng_get` (0x1009bff4). It is `ncfw_trng_sample()` in
`crypto_bind.c`, which repeats that HAL's register sequence (ctrl 0x40020400: clear bits 0xc6, set
0x780, then start bit 0; wait for bit 31; read lo 0x404 / hi 0x408; clear start). The only difference
is that the ready wait is **bounded** (200,000 polls): on timeout it clears start, deinit still runs,
the lock is released and `random()` returns `null`. `fwpatch/tools/verify_addrs.py` pins the HAL's
whole body and literal pool on the image being patched, so the copied sequence cannot drift from it.
Each triple runs under the same lock that Zephyr's `irq_lock()` uses on this ARMv8-M build
(BASEPRI_MAX = 0x20), so no other thread can switch the shared crypto-engine clock off in the middle of
a sample. A continuous self-test rejects an all-ones sample, or a sample equal to the previous one
(the first sample is compared with 0), and returns `null` in that case.

**Residual TRNG risks (not provable from the image):**
* The entropy per sample is unknown.
* The time spent in the ready-poll is unmeasured. IRQs are masked for one sample (8 bytes) at a time,
  at most 200,000 polls (about 1 M instructions, a few ms at 96-192 MHz) if ready never comes.
* A vendor caller that was preempted half-way through its own triple could still be disturbed by ours.
  This is the same race the vendor callers already have with each other.

## What is proven (all by `./build.sh`, ~30 s)

| check | result |
|---|---|
| RFC 7748 5.2 vectors, 1 / 1000 iterations, 6.1 DH, low-order and non-canonical inputs, bit-255 masking, aliasing (ASan+UBSan) | 36/36 pass |
| RFC 7748 **1,000,000-iteration** test (`./build.sh --million`, ~3 min) | pass (`7c3911e0…`) |
| FIPS-197 AES-256, GCM spec AES-256 test cases 13-16 (seal, open, in-place, every bit-flip of ct/tag/AD rejected and output zeroed) | pass |
| SDK Noise_XX vectors (both cases): 4 public keys, the 3 DH outputs of the vector replay equal the SDK's own `_x25519_dh` (pyca/cryptography), msg1/msg2 (1669 B, native seal)/msg3 wires, h1, h2, final hash, msg2 payload (native open), both transport_check ciphertexts | **ALL PASS, byte-exact** |
| differential vs node:crypto: 3,000 random + 52 edge-case X25519 (p, p+1, 2^255-1, small-order …, top bit set) and 3,000 random AES-256-GCM seal/open/tamper (0-4000 B, 0-80 B AD) | 12,054 / 12,054 match |
| binding glue on the host with a mock firmware (ASan+UBSan): argument validation, null returns, AD undefined==null==empty, empty-plaintext `0`, no leaked/double-freed ArrayBuffers, TRNG call order, stuck-TRNG rejection, never-ready TRNG -> null with deinit still called | 60/60 pass |
| **linked blob on unicorn Cortex-M33** with the firmware API emulated at its absolute addresses and the TRNG register block emulated: same functional checks, the 14 expected entry points called with the expected register arguments and nothing else, TRNG registers touched only under BASEPRI 0x20 with the HAL's cfg bits, a never-ready TRNG gives `null` after 200,002 polls, BASEPRI restored | ALL PASS |
| M33 build of the core equals the host build (X25519 RFC vector, GCM 64 B / 1 KiB against the host library, tampered input rejected) | pass |
| constant time on the M33 machine code: X25519 has identical PC **and** memory-address traces for 3 random secret scalar/point pairs. AES-GCM seal/open have identical PC traces (IT-predicated slots excluded: Cortex-M issues them as NOPs when their condition fails) | pass |
| `gxws.c` + `crypto_bind.c` compile as one translation unit | pass |
| TRNG HAL identification on `app.bin` (`trng_evidence.py`) | ALL OK |

### Size (clang `-Os`, same flags as `bindings/build.sh`; minilink output)

* `crypto_bind.bin` = **7,350 bytes** in total (X25519 + AES-256-GCM + TRNG + JS glue + strings).
  Of that, `x25519.o` is 3,162 B of text and `aesgcm.o` 2,326 B (base 0x102e0000, build reproducible).
* With `-DNC_FAST_MUL=0 -DNC_FAST_AES=0` (loops not unrolled): 5,218 bytes, about 4x slower X25519.

### Speed (unicorn Cortex-M33, instruction count is exact; cycles are a model estimate)

| operation | instructions | est. cycles (M33 timing model, low..high) | stack |
|---|---|---|---|
| X25519 (one scalar mult) | 1,724,173 | 1.96 M .. 2.86 M | 1,228 B via binding (1,660 B in the bench harness) |
| AES-256-GCM seal 64 B + 32 B AD | 55,338 | 59 k .. 69 k (incl. key schedule + H) | ~0.9 KB via binding |
| AES-256-GCM seal 1 KiB + 32 B AD | 462,329 | 490 k .. 581 k (≈ 480..570 cycles/byte) | |
| random(32) | 648 incl. 4 emulated samples (ready after 3 polls each) | (real ready-poll time unknown) | 64 B |

The cycle model counts loads at 1-2, LDRD/STRD at 2-3, LDM/POP at 1+n, 64-bit multiplies at 1-2, plus
1-2 cycles per taken branch. It ignores XIP-flash/cache misses. The CPU clock is **not known**: the
firmware has DVFS, and no frequency table was found. At 96 MHz one X25519 takes about 20-30 ms, so the
initiator's Noise XX work (5 X25519: 2 key generations + 3 DH) is about 100-150 ms. At 192 MHz it is about half of
that. The pure-JS X25519 counted in the previous run took about 217 M QuickJS-level instructions, so the
native one is about 100x fewer. GCM throughput is about 170-200 KB/s at 96 MHz (about 5.5 ms per KiB). **Not measured on hardware.**

## What is NOT proven

* Nothing has run on the watch: not the TRNG, not timing, not the real Glyphix JsValue functions
  (they are emulated from their reverse-engineered contracts; the addresses are those sigmatched by
  the bindings run).
* TRNG entropy quality and ready-poll latency.
* The S-box lookups use data-dependent SRAM addresses. That this is timing-safe depends on there being
  no cache in front of SRAM on the ATS3085S (assumed; the Cortex-M33 core itself has none).
  X25519 and GHASH have no data-dependent addresses.
* The behaviour of the firmware's `newArrayBuffer(0)`, which is avoided by design.
* Unicorn executes the M33 instruction set but is not cycle-accurate, so cycles are estimates.

## Running

```
./build.sh             # everything above except the 1M-iteration test
./build.sh --million   # + RFC 7748 1,000,000 iterations (~3 min)
```

Python environments can be overridden: `GADGET_PY` needs the SDK deps (pyca/cryptography), `LINK_PY`
needs pyelftools and capstone, `EMU_PY` needs unicorn >= 2.1 and capstone. `APP_BIN` points at the
decompressed vendor app.bin (read only) and `GXWS_C` at the WebSocket binding source. Node.js is needed
for the differential test. Output goes to `build/` only.

## License

All code in this folder was written for this project and is released under **CC0-1.0 / public domain**.
The X25519 design follows SUPERCOP ref10 (field representation, inversion chain) and TweetNaCl, both
public domain. AES and GCM follow FIPS-197 and NIST SP 800-38D. No third-party source was copied.
`tools/minilink.py` is the previous run's own tool. The test vectors come from RFC 7748, FIPS-197,
the GCM specification, and the Muse SDK (`esp32/tests/vectors`, Apache-2.0): the C build reads them from the SDK at test time; the JS tests use an
unmodified copy, `../js/test/vectors/device_handshake_transcript_v1.json` (see THIRD_PARTY_NOTICES.md).
