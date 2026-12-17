// Automatic crypto choice (createAutoCryptoProvider / museDirect): native when the patched
// system.test exposes x25519 / aesgcmSeal / aesgcmOpen / random that pass their known-answer tests,
// pure JS otherwise (stock firmware, gxws-only firmware, or a broken primitive). The native side is a
// mock whose behaviour comes from node:crypto (OpenSSL), test/support/native_crypto_node.mjs.
import { test } from "node:test";
import assert from "node:assert/strict";
import crypto from "node:crypto";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { createAutoCryptoProvider, createJsCryptoProvider, nativeSelfTest } from "../../src/crypto_provider.js";
import { NoiseXXInitiator } from "../../src/noise.js";
import { createMuseDirect } from "../../src/muse_direct.js";
import { nodeNativeCrypto } from "../support/native_crypto_node.mjs";
import { runLoopback, checkLoopback } from "../support/loopback.js";

const here = dirname(fileURLToPath(import.meta.url));
const HS = JSON.parse(readFileSync(join(here, "../vectors/device_handshake_transcript_v1.json"), "utf8"));
const hex = (h) => Uint8Array.from(h.match(/../g) || [], (x) => parseInt(x, 16));
const toHex = (b) => Buffer.from(b).toString("hex");
const ALL_OK = { x25519: "ok", aesgcm: "ok", trng: "ok", version: "gxcrypto-0.1" };

test("node:crypto mock honours the crypto_bind.c contract (sanity of the mock itself)", () => {
  const m = nodeNativeCrypto();
  // RFC 7748 6.1 (Alice/Bob)
  const a = hex("77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a").buffer;
  const bp = hex("de9edb7d7b7dc1b4d35b61c2ece435373f8343c85b78674dadfc7e146f882b4f").buffer;
  assert.equal(toHex(new Uint8Array(m.x25519(a, bp))), "4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742");
  assert.equal(m.x25519(a, new ArrayBuffer(32)), null, "low-order point -> null");
  assert.equal(m.x25519(new Uint8Array(32), bp), null, "typed array instead of ArrayBuffer -> null");
  const k = new ArrayBuffer(32), n = new ArrayBuffer(12);
  const tag = m.aesgcmSeal(k, n, undefined, new ArrayBuffer(0));
  assert.equal(toHex(new Uint8Array(tag)), "530f8afbc74536b9a963b4f1c4cb738b");
  assert.equal(m.aesgcmOpen(k, n, null, tag), 0, "empty plaintext -> number 0");
  const bad = new Uint8Array(tag.slice(0)); bad[0] ^= 1;
  assert.equal(m.aesgcmOpen(k, n, null, bad.buffer), null, "bad tag -> null");
  assert.equal(m.random(0), null);
  assert.equal(m.random(4097), null);
  assert.equal(m.random(32).byteLength, 32);
});

test("patched system.test (gxws + node:crypto-backed native crypto): self-test passes, provider is native+js with TRNG", () => {
  const P = createAutoCryptoProvider(nodeNativeCrypto());
  assert.deepEqual(P.native, ALL_OK);
  assert.equal(P.name, "native+js"); // sha256/hmac stay in JS (crypto_bind.c has none)
  assert.equal(P.rngSource, "trng");
});

test("SDK Noise_XX transcript is byte-exact through the node:crypto-backed native provider", async () => {
  const mod = nodeNativeCrypto();
  const P = createAutoCryptoProvider(mod);
  const before = { ...mod.calls };
  for (const c of HS.cases) {
    const ini = new NoiseXXInitiator(P, { e: { priv: hex(c.initiator_ephemeral_private_hex), pub: hex(c.initiator_ephemeral_public_hex) }, s: { priv: hex(c.initiator_static_private_hex), pub: hex(c.initiator_static_public_hex) } });
    assert.equal(toHex(await ini.writeMessage1(hex(c.msg1_payload_hex))), c.msg1_wire_hex);
    assert.equal(toHex(await ini.readMessage2(hex(c.msg2_wire_hex))), c.msg2_payload_hex);
    assert.equal(toHex(await ini.writeMessage3(hex(c.msg3_payload_hex))), c.msg3_wire_hex);
    assert.equal(toHex(ini.handshakeHash), c.final_handshake_hash_hex);
    const [send, recv] = ini.split();
    const tc = c.transport_check;
    assert.equal(toHex(send.encryptWithAd(new Uint8Array(0), hex(tc.initiator_to_responder_plaintext_hex))), tc.initiator_to_responder_hex);
    assert.equal(toHex(recv.decryptWithAd(new Uint8Array(0), hex(tc.responder_to_initiator_hex))), tc.responder_to_initiator_plaintext_hex);
  }
  assert.equal(mod.calls.badArg, 0, "every argument was a whole ArrayBuffer");
  assert.ok(mod.calls.x25519 - before.x25519 >= 6, "the DH work ran natively");
  assert.ok(mod.calls.seal > before.seal && mod.calls.open > before.open, "AEAD ran natively");
});

test("native (node:crypto) and pure-JS providers agree on 200 random X25519 / AES-GCM cases", async () => {
  const N = createAutoCryptoProvider(nodeNativeCrypto());
  const J = createJsCryptoProvider({ x25519Slice: 509 });
  for (let i = 0; i < 200; i++) {
    const priv = new Uint8Array(crypto.randomBytes(32)), pub = new Uint8Array(crypto.randomBytes(32));
    let a = null, b = null;
    try { a = toHex(await N.x25519(priv, pub)); } catch (e) { a = "refused"; }
    try { b = toHex(await J.x25519(priv, pub)); } catch (e) { b = "refused"; }
    assert.equal(a, b, "x25519 case " + i);
    const k = new Uint8Array(crypto.randomBytes(32)), n = new Uint8Array(crypto.randomBytes(12));
    const ad = new Uint8Array(crypto.randomBytes(i % 40)), pt = new Uint8Array(crypto.randomBytes((i * 37) % 2100));
    const c1 = N.aesgcmEncrypt(k, n, ad, pt), c2 = J.aesgcmEncrypt(k, n, ad, pt);
    assert.equal(toHex(c1), toHex(c2), "gcm seal case " + i);
    assert.equal(toHex(N.aesgcmDecrypt(k, n, ad, c2)), toHex(pt));
    assert.equal(toHex(J.aesgcmDecrypt(k, n, ad, c1)), toHex(pt));
  }
});

test("stock firmware: system.test is an empty object -> pure JS, weak RNG reported", () => {
  const P = createAutoCryptoProvider({});
  assert.equal(P.name, "js");
  assert.equal(P.rngSource, "fallback-weak");
  assert.deepEqual(P.native, { x25519: "absent", aesgcm: "absent", trng: "absent", version: null });
  assert.equal(createAutoCryptoProvider(null).name, "js");
});

test("gxws-only firmware (WebSocket binding, no crypto) -> pure JS", () => {
  const gxOnly = { version: "gxws-0.1", open() {}, send() {}, close() {}, poll() {}, pending() {}, free() {} };
  const P = createAutoCryptoProvider(gxOnly);
  assert.equal(P.name, "js");
  assert.equal(P.native.x25519, "absent");
});

test("a native primitive that fails its known-answer test is replaced by pure JS (per primitive)", async () => {
  const wrongDh = createAutoCryptoProvider(nodeNativeCrypto({ x25519: "wrong" }));
  assert.match(wrongDh.native.x25519, /^failed/);
  assert.equal(wrongDh.native.aesgcm, "ok");
  assert.equal(wrongDh.name, "native+js");
  // the X25519 that is used is the JS one: RFC 7748 vector still right
  const out = await wrongDh.x25519(hex("a546e36bf0527c9d3b16154b82465edd62144c0ac1fc5a18506a2244ba449ac4"), hex("e6db6867583030db3594c1a424b15f7c726624ec26b3353b10a903a6d0ab1c4c"));
  assert.equal(toHex(out), "c3da55379de9c6908e94ea4df28d084f32eccf03491c71f754b4075577a28552");

  assert.match(nativeSelfTest(nodeNativeCrypto({ x25519: "throw" })).x25519, /^failed: native crash/);
  const leaky = createAutoCryptoProvider(nodeNativeCrypto({ gcm: "acceptsBadTag" }));
  assert.equal(leaky.native.aesgcm, "failed: tampered tag accepted");
  const k = new Uint8Array(32).fill(1), n = new Uint8Array(12);
  const ct = leaky.aesgcmEncrypt(k, n, new Uint8Array(0), Uint8Array.of(1, 2, 3));
  ct[0] ^= 1;
  assert.throws(() => leaky.aesgcmDecrypt(k, n, new Uint8Array(0), ct), /authentication/, "JS GCM used instead");
  assert.match(nativeSelfTest(nodeNativeCrypto({ gcm: "wrongTag" })).aesgcm, /^failed: seal/);
});

test("TRNG that returns null or stuck bytes is not trusted; one that fails later makes randomBytes fail closed", () => {
  for (const mode of ["null", "stuck"]) {
    const P = createAutoCryptoProvider(nodeNativeCrypto({ trng: mode }));
    assert.match(P.native.trng, /^failed/);
    assert.equal(P.rngSource, "fallback-weak");
    assert.equal(P.native.x25519, "ok", "the other primitives stay native");
  }
  const P = createAutoCryptoProvider(nodeNativeCrypto({ trng: "failLater" }));
  assert.equal(P.rngSource, "trng");
  assert.throws(() => { for (let i = 0; i < 5; i++) P.randomBytes(32); }, /TRNG failed/);
});

test("museDirect picks the native provider from platform.gxws (patched system.test) and reports it", () => {
  const sysTest = Object.assign({ version: "gxws-0.1", open() {}, poll() {} }, nodeNativeCrypto());
  const md = createMuseDirect({ platform: { gxws: sysTest, storage: { get() {}, set() {}, delete() {} }, log: () => {} } });
  const s = md.status();
  assert.equal(s.crypto, "native+js");
  assert.equal(s.rng, "trng");
  assert.deepEqual(s.crypto_native, ALL_OK);
  const stock = createMuseDirect({ platform: { gxws: {}, storage: { get() {}, set() {}, delete() {} }, log: () => {} } }).status();
  assert.equal(stock.crypto, "js");
  assert.equal(stock.rng, "fallback-weak");
});

test("loadNative returning the watch's module namespace {default: obj} (G11) is unwrapped", () => {
  const sysTest = Object.assign({ version: "gxws-0.1", open() {}, poll() {} }, nodeNativeCrypto());
  const mem = {};
  const storage = { get: (k) => mem[k], set: (k, v) => { mem[k] = v; }, delete: (k) => { delete mem[k]; } };
  const md = createMuseDirect({ platform: { loadNative: () => ({ default: sysTest }), storage, log: () => {} } });
  const s = md.status();
  assert.equal(s.crypto, "native+js");
  assert.equal(s.rng, "trng");
  assert.deepEqual(s.crypto_native, ALL_OK);
  const wrappedGxws = createMuseDirect({ platform: { gxws: { default: sysTest }, storage, log: () => {} } }).status();
  assert.equal(wrappedGxws.crypto, "native+js");
  // stock firmware's system.test is a different module: wrapped or not, it falls back to pure JS
  const stock = createMuseDirect({ platform: { loadNative: () => ({ default: { getById() {}, run() {} } }), storage, log: () => {} } }).status();
  assert.equal(stock.crypto, "js");
});

test("native functions without Function.prototype (no .bind/.call, as on the watch) still work", () => {
  const plain = nodeNativeCrypto();
  const bare = {};
  for (const k of Object.keys(plain)) {
    const f = plain[k];
    if (typeof f !== "function") { bare[k] = f; continue; }
    const g = function (...a) { return f(...a); };
    Object.setPrototypeOf(g, null); // typeof g === "function", but g.bind / g.call are undefined
    bare[k] = g;
  }
  assert.equal(typeof bare.x25519, "function");
  assert.equal(bare.x25519.bind, undefined);
  const mem = {};
  const storage = { get: (k) => mem[k], set: (k, v) => { mem[k] = v; } };
  const md = createMuseDirect({ platform: { loadNative: () => ({ default: Object.assign({ version: "gxws-0.1", open() {}, poll() {} }, bare) }), storage, log: () => {} } });
  const s = md.status();
  assert.equal(s.crypto, "native+js");
  assert.equal(s.rng, "trng");
  assert.deepEqual(s.crypto_native, ALL_OK);
});

test("ask() end to end over the mocked gxws with the node:crypto native crypto on the same system.test object", async () => {
  const mod = nodeNativeCrypto();
  const r = await runLoopback({ transport: "gxws", autoCrypto: true, cryptoMod: mod });
  assert.deepEqual(checkLoopback(r, { transport: "gxws" }), []);
  assert.equal(r.status.crypto, "native+js");
  assert.equal(r.status.rng, "trng");
  assert.deepEqual(r.status.crypto_native, ALL_OK);
  assert.ok(mod.calls.x25519 >= 2 + 4, "self-test + handshake DH ran natively"); // KAT (2) + e keygen, ee, es, se (s keygen may come from storage)
  assert.ok(mod.calls.seal > 2 && mod.calls.open > 2, "transport AEAD ran natively");
  assert.equal(mod.calls.badArg, 0);
});

test("ask() end to end over the mocked websocketfactory with platform.nativeCrypto, and with no native crypto at all", async () => {
  const mod = nodeNativeCrypto();
  const r = await runLoopback({ transport: "websocketfactory", autoCrypto: true, cryptoMod: mod });
  assert.deepEqual(checkLoopback(r, { transport: "websocketfactory" }), []);
  assert.equal(r.status.crypto, "native+js");
  const j = await runLoopback({ transport: "websocketfactory", autoCrypto: true });
  assert.deepEqual(checkLoopback(j, { transport: "websocketfactory" }), []);
  assert.equal(j.status.crypto, "js");
});
