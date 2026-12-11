// A mock of the patched firmware's native crypto on system.test (inwatch/native/crypto_bind.c, linked
// by inwatch/fwpatch), with its behaviour backed by node:crypto (OpenSSL), so the watch code is tested
// against an implementation that shares nothing with noisecrypto.js.
//
// Contract mirrored from crypto_bind.c (native/README.md "JS API"):
//   x25519(scalar AB32, point AB32)            -> AB32 | null (bad args, low-order point / all-zero result)
//   aesgcmSeal(key AB32, nonce AB12, ad, pt AB) -> AB(pt+16) | null      ad: AB | null | undefined
//   aesgcmOpen(key AB32, nonce AB12, ad, ct AB) -> AB(ct-16) | 0 (valid tag, EMPTY plaintext) | null (bad tag / args)
//   random(n 1..4096)                          -> AB(n) | null
//   cryptoVersion                              -> "gxcrypto-0.1"
// Every byte argument must be a whole ArrayBuffer: anything else counts as a bad argument (null), as
// in the firmware where JS_GetArrayBuffer fails on a typed array.
import crypto from "node:crypto";

const PKCS8_X25519 = Buffer.from("302e020100300506032b656e04220420", "hex");
const SPKI_X25519 = Buffer.from("302a300506032b656e032100", "hex");
const isAB = (x) => x instanceof ArrayBuffer;
const adOk = (x) => x == null || isAB(x);
const toAB = (buf) => { const u = new Uint8Array(buf.length); u.set(buf); return u.buffer; };

/**
 * opts: { x25519: "ok" | "wrong" | "throw", gcm: "ok" | "acceptsBadTag" | "wrongTag",
 *         trng: "ok" | "null" | "stuck" | "failLater" }
 */
export function nodeNativeCrypto(opts = {}) {
  const o = Object.assign({ x25519: "ok", gcm: "ok", trng: "ok" }, opts);
  const calls = { x25519: 0, seal: 0, open: 0, random: 0, badArg: 0 };
  return {
    calls,
    cryptoVersion: "gxcrypto-0.1",
    x25519(s, p) {
      calls.x25519++;
      if (o.x25519 === "throw") throw new Error("native crash");
      if (!isAB(s) || !isAB(p) || s.byteLength !== 32 || p.byteLength !== 32) { calls.badArg++; return null; }
      let out;
      try {
        const privateKey = crypto.createPrivateKey({ key: Buffer.concat([PKCS8_X25519, Buffer.from(s)]), format: "der", type: "pkcs8" });
        const pb = Buffer.from(p); pb[31] &= 0x7f; // RFC 7748: the top bit of u is ignored
        const publicKey = crypto.createPublicKey({ key: Buffer.concat([SPKI_X25519, pb]), format: "der", type: "spki" });
        out = crypto.diffieHellman({ privateKey, publicKey });
      } catch (e) { return null; } // OpenSSL refuses an all-zero shared secret (low-order point)
      if (out.every((b) => b === 0)) return null;
      if (o.x25519 === "wrong") out[0] ^= 1;
      return toAB(out);
    },
    aesgcmSeal(k, n, ad, pt) {
      calls.seal++;
      if (!isAB(k) || !isAB(n) || !adOk(ad) || !isAB(pt) || k.byteLength !== 32 || n.byteLength !== 12) { calls.badArg++; return null; }
      const c = crypto.createCipheriv("aes-256-gcm", Buffer.from(k), Buffer.from(n));
      if (ad && ad.byteLength) c.setAAD(Buffer.from(ad));
      const out = Buffer.concat([c.update(Buffer.from(pt)), c.final(), c.getAuthTag()]);
      if (o.gcm === "wrongTag") out[out.length - 1] ^= 1;
      return toAB(out);
    },
    aesgcmOpen(k, n, ad, ct) {
      calls.open++;
      if (!isAB(k) || !isAB(n) || !adOk(ad) || !isAB(ct) || k.byteLength !== 32 || n.byteLength !== 12 || ct.byteLength < 16) { calls.badArg++; return null; }
      const b = Buffer.from(ct);
      const d = crypto.createDecipheriv("aes-256-gcm", Buffer.from(k), Buffer.from(n));
      if (ad && ad.byteLength) d.setAAD(Buffer.from(ad));
      d.setAuthTag(b.subarray(b.length - 16));
      let pt;
      try { pt = Buffer.concat([d.update(b.subarray(0, b.length - 16)), d.final()]); } catch (e) {
        if (o.gcm !== "acceptsBadTag") return null;
        pt = Buffer.alloc(b.length - 16);
      }
      return pt.length === 0 ? 0 : toAB(pt);
    },
    random(n) {
      calls.random++;
      if (typeof n !== "number" || n < 1 || n > 4096) return null;
      if (o.trng === "null") return null;
      if (o.trng === "stuck") return toAB(Buffer.alloc(n, 0x5a));
      if (o.trng === "failLater" && calls.random > 3) return null;
      return toAB(crypto.randomBytes(n));
    },
  };
}
