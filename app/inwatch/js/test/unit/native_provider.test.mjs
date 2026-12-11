// createNativeCryptoProvider against a mock of inwatch/native/crypto_bind.c's JS
// contract (README "JS API"): x25519 -> AB32|null, aesgcmSeal -> AB|null,
// aesgcmOpen -> AB | 0 (empty plaintext) | null (bad tag), random(n<=4096) -> AB|null.
// Every argument must be a whole ArrayBuffer (the mock enforces it).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import NC from "../../src/noisecrypto.js";
import { createNativeCryptoProvider } from "../../src/crypto_provider.js";
import { NoiseXXInitiator } from "../../src/noise.js";

const here = dirname(fileURLToPath(import.meta.url));
const HS = JSON.parse(readFileSync(join(here, "../vectors/device_handshake_transcript_v1.json"), "utf8"));
const hex = (h) => Uint8Array.from(h.match(/../g) || [], (x) => parseInt(x, 16));
const toHex = (b) => Buffer.from(b).toString("hex");

function cryptoBindMock({ trngFails = false } = {}) {
  const calls = { x25519: 0, seal: 0, open: 0, random: 0, badArg: 0 };
  const isAB = (x) => x instanceof ArrayBuffer;
  const adOk = (x) => x == null || isAB(x);
  return {
    calls,
    x25519(s, p) {
      calls.x25519++;
      if (!isAB(s) || !isAB(p) || s.byteLength !== 32 || p.byteLength !== 32) { calls.badArg++; return null; }
      const out = NC.scalarMult(new Uint8Array(s), new Uint8Array(p));
      return out.every((b) => b === 0) ? null : out.slice().buffer;
    },
    aesgcmSeal(k, n, ad, pt) {
      calls.seal++;
      if (!isAB(k) || !isAB(n) || !adOk(ad) || !isAB(pt)) { calls.badArg++; return null; }
      return new NC.Gcm(new Uint8Array(k)).seal(new Uint8Array(n), new Uint8Array(ad || new ArrayBuffer(0)), new Uint8Array(pt)).slice().buffer;
    },
    aesgcmOpen(k, n, ad, ct) {
      calls.open++;
      if (!isAB(k) || !isAB(n) || !adOk(ad) || !isAB(ct)) { calls.badArg++; return null; }
      try {
        const pt = new NC.Gcm(new Uint8Array(k)).open(new Uint8Array(n), new Uint8Array(ad || new ArrayBuffer(0)), new Uint8Array(ct));
        return pt.length === 0 ? 0 : pt.slice().buffer;
      } catch (e) { return null; }
    },
    random(n) {
      calls.random++;
      if (trngFails && calls.random > 1) return null;
      return Uint8Array.from({ length: n }, (_, i) => (i * 131 + calls.random) & 255).buffer;
    },
  };
}

test("crypto_bind.c contract: provider is native+js with the TRNG, SDK handshake byte-exact", async () => {
  const mod = cryptoBindMock();
  const P = createNativeCryptoProvider(mod);
  assert.equal(P.name, "native+js"); // no native sha256/hmac
  assert.equal(P.rngSource, "trng");
  for (const c of HS.cases) {
    const ini = new NoiseXXInitiator(P, { e: { priv: hex(c.initiator_ephemeral_private_hex), pub: hex(c.initiator_ephemeral_public_hex) }, s: { priv: hex(c.initiator_static_private_hex), pub: hex(c.initiator_static_public_hex) } });
    assert.equal(toHex(await ini.writeMessage1(hex(c.msg1_payload_hex))), c.msg1_wire_hex);
    assert.equal(toHex(await ini.readMessage2(hex(c.msg2_wire_hex))), c.msg2_payload_hex);
    assert.equal(toHex(await ini.writeMessage3(hex(c.msg3_payload_hex))), c.msg3_wire_hex);
    assert.equal(toHex(ini.handshakeHash), c.final_handshake_hash_hex);
  }
  assert.equal(mod.calls.badArg, 0, "every argument was a whole ArrayBuffer");
  assert.ok(mod.calls.x25519 >= 6 && mod.calls.seal > 0 && mod.calls.open > 0);
});

test("crypto_bind.c contract: 0 = empty plaintext, null = bad tag, null x25519 = low-order", async () => {
  const P = createNativeCryptoProvider(cryptoBindMock());
  const k = new Uint8Array(32).fill(7), n = new Uint8Array(12);
  const ct = P.aesgcmEncrypt(k, n, new Uint8Array(0), new Uint8Array(0));
  assert.equal(ct.length, 16);
  assert.deepEqual([...P.aesgcmDecrypt(k, n, new Uint8Array(0), ct)], []);
  const big = P.aesgcmEncrypt(k, n, Uint8Array.of(1, 2), new Uint8Array(1000).fill(3));
  assert.equal(P.aesgcmDecrypt(k, n, Uint8Array.of(1, 2), big).length, 1000);
  big[5] ^= 1;
  assert.throws(() => P.aesgcmDecrypt(k, n, Uint8Array.of(1, 2), big), /authentication/);
  // subarray views are copied to whole buffers before the call
  const view = new Uint8Array(64).fill(9).subarray(16, 48);
  assert.equal(P.aesgcmEncrypt(view, n, new Uint8Array(0), Uint8Array.of(1)).length, 17);
  await assert.rejects(P.x25519(new Uint8Array(32).fill(1), new Uint8Array(32)), /low-order|refused/);
});

test("TRNG that starts failing makes randomBytes fail closed", () => {
  const P = createNativeCryptoProvider(cryptoBindMock({ trngFails: true }));
  assert.equal(P.rngSource, "trng");
  assert.throws(() => P.randomBytes(32), /TRNG failed/);
});
