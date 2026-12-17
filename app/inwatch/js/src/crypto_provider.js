// The crypto provider: the only place the relay touches cryptographic
// primitives. Everything else (Noise, transport) calls this small interface,
// so a native binding from the firmware patch can replace the pure-JS code
// function by function.
//
// Provider interface (all byte strings are Uint8Array):
//   name                               "js" | "native" | "native+js"
//   x25519(priv32, pub32)  -> Promise<Uint8Array(32)>   raw X25519 (RFC 7748, clamps priv)
//   x25519Base(priv32)     -> Promise<Uint8Array(32)>   public key for priv
//   aesgcmEncrypt(key32, nonce12, ad, pt) -> Uint8Array  ciphertext || 16-byte tag
//   aesgcmDecrypt(key32, nonce12, ad, ct) -> Uint8Array  plaintext; throws on a bad tag
//   sha256(data)           -> Uint8Array(32)
//   hmac(key, data)        -> Uint8Array(32)             HMAC-SHA256
//   randomBytes(n)         -> Uint8Array(n)
//   rngSource              "trng" | "fallback-weak"
//
// x25519 is asynchronous because the pure-JS ladder (~25 ms on a Mac, seconds
// on the Cortex-M33) runs in setTimeout slices to keep the watch UI and its
// watchdog alive. Everything else is synchronous, which keeps Noise nonces in
// strict call order without any promise chaining.

import NC from "./noisecrypto.js";
import { concat, toU8, toArrayBuffer, fromHex, toHex } from "./bytes.js";
import { createRandom } from "./random.js";

const BASE = (() => { const b = new Uint8Array(32); b[0] = 9; return b; })();

/**
 * Pure-JS provider (noisecrypto.js). opts:
 *   rng          { randomBytes, source }   (default: createRandom())
 *   x25519Slice  ladder steps per setTimeout tick (default 16; 509 steps per X25519)
 */
export function createJsCryptoProvider({ rng = null, x25519Slice = 16 } = {}) {
  const r = rng || createRandom();
  const gcms = new WeakMap(); // key Uint8Array -> expanded AES/GHASH state
  const gcm = (key) => {
    let g = gcms.get(key);
    if (!g) { g = new NC.Gcm(key); gcms.set(key, g); }
    return g;
  };
  const x25519 = (priv, pub) => new Promise((resolve, reject) => {
    NC.scalarMultAsync(priv, pub, (err, out) => (err ? reject(err) : resolve(out)), x25519Slice);
  });
  return {
    name: "js",
    rngSource: r.source || "fallback-weak",
    x25519,
    x25519Base: (priv) => x25519(priv, BASE),
    aesgcmEncrypt: (key, nonce, ad, pt) => gcm(key).seal(nonce, ad, pt),
    aesgcmDecrypt: (key, nonce, ad, ct) => gcm(key).open(nonce, ad, ct),
    sha256: (d) => NC.sha256(d),
    hmac: (k, d) => NC.hmacSha256(k, d),
    randomBytes: (n) => r.randomBytes(n),
    addEntropy: (b) => { if (r.addEntropy) r.addEntropy(b); },
  };
}

// Names a native module may use for each primitive (first match wins). The
// native functions take and return ArrayBuffers (the gxws binding style).
// inwatch/native/crypto_bind.c (linked onto system.test next to gxws) exports
// x25519, aesgcmSeal, aesgcmOpen and random(n<=4096); it has no sha256/hmac,
// so those stay in JS (provider name "native+js").
export const NATIVE_NAMES = {
  x25519: ["x25519", "scalarMult"],
  aesgcmEncrypt: ["aesgcmEncrypt", "aesgcmSeal", "gcmSeal"],
  aesgcmDecrypt: ["aesgcmDecrypt", "aesgcmOpen", "gcmOpen"],
  sha256: ["sha256"],
  hmac: ["hmacSha256", "hmac"],
  trng: ["trng", "random", "randomBytes", "getRandom"],
};

function pick(mod, names) {
  if (!mod) return null;
  // Called as a method, not through .bind/.call: the watch's native functions are callable but do not
  // inherit Function.prototype ("not a function" from fn.bind on the watch, 2026-12-12).
  for (const n of names) if (typeof mod[n] === "function") return (...args) => mod[n](...args);
  return null;
}

/**
 * `require('@system.test')` on the watch returns the module namespace `{default: obj}` (the firmware's
 * loader adds a single "default" export; seen on the patched watch in G11 and in the emulator). Returns
 * `obj` for such a wrapper and the value itself otherwise.
 */
export function unwrapNativeModule(m) {
  if (!m || (typeof m !== "object" && typeof m !== "function")) return m;
  const d = m.default;
  if (d && (typeof d === "object" || typeof d === "function") && typeof m.open !== "function" &&
      typeof m.x25519 !== "function" && typeof m.random !== "function") return d;
  return m;
}

/** The native TRNG function of a module, if it has one: function(n) -> ArrayBuffer. */
export function findNativeTrng(mod) { return pick(mod, NATIVE_NAMES.trng); }

/**
 * Provider that uses native functions where `mod` has them and the pure-JS
 * provider for the rest. A native aesgcmDecrypt may signal a bad tag by
 * returning undefined/null or by throwing; both become an Error here.
 */
export function createNativeCryptoProvider(mod, { x25519Slice = 16 } = {}) {
  const trng = findNativeTrng(mod);
  const js = createJsCryptoProvider({ rng: createRandom({ trng }), x25519Slice });
  const nx = pick(mod, NATIVE_NAMES.x25519);
  const ne = pick(mod, NATIVE_NAMES.aesgcmEncrypt);
  const nd = pick(mod, NATIVE_NAMES.aesgcmDecrypt);
  const ns = pick(mod, NATIVE_NAMES.sha256);
  const nh = pick(mod, NATIVE_NAMES.hmac);
  const ab = toArrayBuffer;
  const used = [nx, ne, nd, ns, nh].filter(Boolean).length;
  const p = { ...js };
  if (nx) {
    p.x25519 = (priv, pub) => new Promise((resolve, reject) => {
      // Defer one tick so callers see the same async shape as the JS ladder.
      setTimeout(() => {
        try {
          const out = nx(ab(priv), ab(pub));
          // inwatch/native crypto_bind.c returns null for bad args or an all-zero (low-order) result
          if (out == null || typeof out === "number") throw new Error("X25519: native x25519 refused the key (low-order point or bad arguments)");
          const r = toU8(out).slice();
          if (r.length !== 32) throw new Error("X25519: native x25519 returned " + r.length + " bytes");
          resolve(r);
        } catch (e) { reject(e); }
      }, 0);
    });
    p.x25519Base = (priv) => p.x25519(priv, BASE);
  }
  if (ne) {
    p.aesgcmEncrypt = (k, n, ad, pt) => {
      const out = ne(ab(k), ab(n), ab(ad), ab(pt));
      if (out == null || typeof out === "number") throw new Error("GCM: native seal failed");
      const r = toU8(out).slice();
      if (r.length !== pt.length + 16) throw new Error("GCM: native seal returned a wrong length");
      return r;
    };
  }
  if (nd) {
    p.aesgcmDecrypt = (k, n, ad, ct) => {
      const out = nd(ab(k), ab(n), ab(ad), ab(ct));
      if (out == null || out === -1 || out === false) throw new Error("GCM: authentication failed");
      // crypto_bind.c returns the number 0 for a valid tag with an EMPTY plaintext
      if (out === 0) { if (ct.length !== 16) throw new Error("GCM: authentication failed"); return new Uint8Array(0); }
      const r = toU8(out).slice();
      if (r.length !== ct.length - 16) throw new Error("GCM: native open returned a wrong length");
      return r;
    };
  }
  if (ns) p.sha256 = (d) => toU8(ns(ab(d))).slice();
  if (nh) p.hmac = (k, d) => toU8(nh(ab(k), ab(d))).slice();
  p.name = used === 5 ? "native" : used ? "native+js" : "js";
  p.rngSource = trng ? "trng" : js.rngSource;
  return p;
}

// ---- automatic choice: native when the patched system.test has working crypto, pure JS otherwise ----
//
// The fwpatch firmware adds x25519 / aesgcmSeal / aesgcmOpen / random to the system.test object next
// to the gxws WebSocket functions. On stock firmware system.test is an empty object, and a gxws-only
// build has no crypto. Every native primitive must pass a known-answer test before it is trusted; a
// primitive that is missing or fails its test falls back to the pure-JS code (per primitive).
const KAT = {
  // RFC 7748 section 5.2, first vector
  x25519: { k: "a546e36bf0527c9d3b16154b82465edd62144c0ac1fc5a18506a2244ba449ac4",
    u: "e6db6867583030db3594c1a424b15f7c726624ec26b3353b10a903a6d0ab1c4c",
    out: "c3da55379de9c6908e94ea4df28d084f32eccf03491c71f754b4075577a28552" },
  // GCM specification AES-256 test case 16 (key, iv, aad, pt -> ct || tag)
  gcm: { k: "feffe9928665731c6d6a8f9467308308feffe9928665731c6d6a8f9467308308", n: "cafebabefacedbaddecaf888",
    a: "feedfacedeadbeeffeedfacedeadbeefabaddad2",
    p: "d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a721c3c0c95956809532fcf0e2449a6b525b16aedf5aa0de657ba637b39",
    c: "522dc1f099567d07f47f37a32a84427d643a8cdcbfe5c0c97598a2bd2555d1aa8cb08e48590dbb3da7b08b1056828838c5f61e6393ba7a0abcc9f66276fc6ece0f4e1768cddf8853bb2d551b" },
  // GCM test case 13: zero key / iv, empty plaintext -> tag only
  gcmEmptyTag: "530f8afbc74536b9a963b4f1c4cb738b",
};

const asBytes = (out) => (out == null || typeof out === "number" ? null : toU8(out));

/**
 * Known-answer tests of a native crypto module (synchronous; one native X25519 and four GCM calls).
 * -> { x25519, aesgcm, trng: "ok" | "absent" | "failed: <why>", version }
 */
export function nativeSelfTest(mod) {
  const res = { x25519: "absent", aesgcm: "absent", trng: "absent", version: null };
  if (!mod || typeof mod !== "object" && typeof mod !== "function") return res;
  try { if (typeof mod.cryptoVersion === "string") res.version = mod.cryptoVersion; } catch (e) { /* ignore */ }
  const ab = toArrayBuffer;
  const nx = pick(mod, NATIVE_NAMES.x25519);
  if (nx) {
    try {
      const r = asBytes(nx(ab(fromHex(KAT.x25519.k)), ab(fromHex(KAT.x25519.u))));
      const low = nx(ab(fromHex(KAT.x25519.k)), ab(new Uint8Array(32)));
      if (!r || toHex(r) !== KAT.x25519.out) res.x25519 = "failed: RFC 7748 vector mismatch";
      else if (low != null && typeof low !== "number") res.x25519 = "failed: low-order point accepted";
      else res.x25519 = "ok";
    } catch (e) { res.x25519 = "failed: " + ((e && e.message) || e); }
  }
  const ne = pick(mod, NATIVE_NAMES.aesgcmEncrypt);
  const nd = pick(mod, NATIVE_NAMES.aesgcmDecrypt);
  if (ne && nd) {
    try {
      const g = KAT.gcm;
      const k = ab(fromHex(g.k)), n = ab(fromHex(g.n)), a = ab(fromHex(g.a));
      const ct = asBytes(ne(k, n, a, ab(fromHex(g.p))));
      const pt = asBytes(nd(k, n, a, ab(fromHex(g.c))));
      const bad = fromHex(g.c); bad[bad.length - 1] ^= 1;
      const tampered = nd(k, n, a, ab(bad));
      const z32 = ab(new Uint8Array(32)), z12 = ab(new Uint8Array(12));
      const tag = asBytes(ne(z32, z12, null, ab(new Uint8Array(0))));
      const empty = nd(z32, z12, null, ab(fromHex(KAT.gcmEmptyTag)));
      if (!ct || toHex(ct) !== g.c) res.aesgcm = "failed: seal vector mismatch";
      else if (!pt || toHex(pt) !== g.p) res.aesgcm = "failed: open vector mismatch";
      else if (!(tampered == null || tampered === -1 || tampered === false)) res.aesgcm = "failed: tampered tag accepted";
      else if (!tag || toHex(tag) !== KAT.gcmEmptyTag) res.aesgcm = "failed: empty-plaintext tag mismatch";
      else if (!(empty === 0 || (asBytes(empty) && asBytes(empty).length === 0))) res.aesgcm = "failed: empty plaintext not returned";
      else res.aesgcm = "ok";
    } catch (e) { res.aesgcm = "failed: " + ((e && e.message) || e); }
  } else if (ne || nd) res.aesgcm = "failed: only one of seal/open present";
  const trng = findNativeTrng(mod);
  if (trng) {
    try {
      const a1 = asBytes(trng(32)), a2 = asBytes(trng(32));
      const flat = (b) => b.every((x) => x === b[0]);
      if (!a1 || !a2 || a1.length !== 32 || a2.length !== 32) res.trng = "failed: wrong length or null";
      else if (flat(a1) || flat(a2) || toHex(a1) === toHex(a2)) res.trng = "failed: stuck output";
      else res.trng = "ok";
    } catch (e) { res.trng = "failed: " + ((e && e.message) || e); }
  }
  return res;
}

/**
 * The provider museDirect uses. mod: require('@system.test') on the watch (or any module with the
 * crypto_bind.c names), or null. Runs nativeSelfTest(mod) and builds a provider from the primitives
 * that passed; everything else is pure JS. provider.native carries the self-test result.
 */
export function createAutoCryptoProvider(mod, { x25519Slice = 16 } = {}) {
  const st = nativeSelfTest(mod);
  const use = {};
  if (st.x25519 === "ok") use.x25519 = pick(mod, NATIVE_NAMES.x25519);
  if (st.aesgcm === "ok") { use.aesgcmSeal = pick(mod, NATIVE_NAMES.aesgcmEncrypt); use.aesgcmOpen = pick(mod, NATIVE_NAMES.aesgcmDecrypt); }
  if (st.trng === "ok") use.random = findNativeTrng(mod);
  const p = Object.keys(use).length ? createNativeCryptoProvider(use, { x25519Slice }) : createJsCryptoProvider({ x25519Slice });
  p.native = st;
  return p;
}

/** Noise HKDF with 2 outputs (noise_xx.py _hkdf2) on a provider. */
export function hkdf2(provider, ck, ikm) {
  const t = provider.hmac(ck, ikm);
  const o1 = provider.hmac(t, Uint8Array.of(1));
  const o2 = provider.hmac(t, concat(o1, Uint8Array.of(2)));
  return [o1, o2];
}
