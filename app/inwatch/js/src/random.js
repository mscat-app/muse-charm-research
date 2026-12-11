// Randomness for keys, chunk ids and request ids.
//
// Preferred: a native TRNG exposed by the patched firmware (the ATS3085S has a
// hardware TRNG, hal_trng_get_generated_random_number). Its bytes are fed into
// an HMAC-DRBG (SHA-256) on every call, so a TRNG that is weaker than claimed is
// still whitened.
//
// Fallback (source "fallback-weak", CLEARLY WEAKER): stock Glyphix JS has no
// CSPRNG at all. We mix timer jitter (busy-loop iteration counts between clock
// ticks), Math.random() output, Date.now() and anything the app passes to
// addEntropy() (sensor samples, microphone noise, ...) through SHA-256 into the
// HMAC-DRBG, and add a little fresh jitter on every call. QuickJS Math.random
// is xorshift64* seeded from the clock, so an attacker who can guess boot time
// and timing may be able to reconstruct keys. Use it for development, and use
// the native TRNG on a real watch. museDirect refuses to connect to the real Muse with this source
// unless config.allowWeakRng is set (or config.test points at a local fake).

import NC from "./noisecrypto.js";
import { toU8 } from "./bytes.js";

function nowMs() { return Date.now(); }

/** Busy-loop iteration counts across `ticks` clock edges: the low bits carry jitter. */
export function sampleJitter(ticks = 8, maxSpin = 200000) {
  const out = new Uint8Array(ticks * 4);
  let last = nowMs();
  for (let t = 0; t < ticks; t++) {
    let n = 0;
    let cur = last;
    while (cur === last && n < maxSpin) { n++; cur = nowMs(); }
    last = cur;
    out[4 * t] = n & 255; out[4 * t + 1] = (n >>> 8) & 255;
    out[4 * t + 2] = cur & 255; out[4 * t + 3] = (Math.random() * 256) & 255;
  }
  return out;
}

function weakBytes(n) {
  const b = new Uint8Array(n + 8);
  for (let i = 0; i < n; i++) b[i] = Math.floor(Math.random() * 256);
  let t = nowMs();
  for (let i = n; i < n + 8; i++) { b[i] = t & 255; t = Math.floor(t / 256); }
  // Glyphix exposes a native clock hook; its value (if any) is extra jitter.
  try {
    if (typeof globalThis.__date_clock === "function") {
      const v = Number(globalThis.__date_clock()) || 0;
      b[0] ^= v & 255; b[1] ^= (v / 256) & 255;
    }
  } catch (e) { /* not available */ }
  return b;
}

/**
 * createRandom({ trng }) -> { source, randomBytes(n), addEntropy(bytes) }
 *   trng: optional function(n) -> ArrayBuffer | Uint8Array of hardware random bytes.
 */
export function createRandom({ trng = null, jitterTicks = 16 } = {}) {
  const drbg = new NC.Drbg();
  let source = "fallback-weak";
  let hw = null;
  if (typeof trng === "function") {
    try {
      const raw = trng(32);
      const probe = raw == null || typeof raw === "number" ? null : toU8(raw);
      if (probe && probe.length === 32) {
        hw = (n) => {
          const out = trng(n);
          // crypto_bind.c random(): null when the TRNG's continuous self-test fails. Fail closed.
          const b = out == null || typeof out === "number" ? null : toU8(out);
          if (!b || b.length !== n) throw new Error("TRNG failed (hardware self-test)");
          return b;
        };
        source = "trng"; drbg.addEntropy(probe);
      }
    } catch (e) { hw = null; }
  }
  if (!hw) drbg.addEntropy(NC.sha256(sampleJitter(jitterTicks), weakBytes(64)));
  return {
    source,
    addEntropy(bytes) { drbg.addEntropy(NC.sha256(toU8(bytes), weakBytes(8))); },
    randomBytes(n) {
      if (hw) { drbg.addEntropy(hw(32)); drbg.addEntropy(weakBytes(0)); } // + clock bytes: cheap defence in depth
      else drbg.addEntropy(NC.sha256(sampleJitter(2, 5000), weakBytes(16)));
      return drbg.randomBytes(n);
    },
  };
}

/** RFC 4122 version 4 UUID string from a randomBytes source. */
export function uuid4(rng) {
  const b = rng.randomBytes(16);
  b[6] = (b[6] & 0x0f) | 0x40;
  b[8] = (b[8] & 0x3f) | 0x80;
  const h = NC.toHex(b);
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
}
