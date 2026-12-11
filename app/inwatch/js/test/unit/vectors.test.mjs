// Watch-side Noise / envelope / framing / transport against the SDK, byte for byte.
// The same assertions as the cloud relay's test/unit/noise.test.mjs, on the
// BigInt-free watch modules and the pure-JS crypto provider (plus a mock
// "native" provider that goes through the ArrayBuffer interface).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { createHash } from "node:crypto";
import { NoiseXXInitiator, CipherState, NoiseProtocolError } from "../../src/noise.js";
import * as E from "../../src/envelope.js";
import { encodeNoiseFrames, NoiseFrameDecoder } from "../../src/framing.js";
import { NoiseTransport } from "../../src/transport.js";
import { encodeMessage, MessageDecoder } from "../../src/link.js";
import { createJsCryptoProvider, createNativeCryptoProvider } from "../../src/crypto_provider.js";
import { varint64, readVarint, int64Parts } from "../../src/proto.js";
import NC from "../../src/noisecrypto.js";

const here = dirname(fileURLToPath(import.meta.url));
const SDK = process.env.MUSE_SDK_DIR || join(here, "../../../../../third_party/muse-gadget-sdk");
const hex = (h) => Uint8Array.from(h.match(/../g) || [], (x) => parseInt(x, 16));
const toHex = (b) => Buffer.from(b).toString("hex");
const sha = (b) => createHash("sha256").update(b).digest("hex");
const data = (n, seed) => Uint8Array.from({ length: n }, (_, i) => (i * 7 + seed) % 251);
const W = JSON.parse(readFileSync(join(here, "../vectors/sdk_wire_vectors.json"), "utf8"));
const HS = JSON.parse(readFileSync(join(here, "../vectors/device_handshake_transcript_v1.json"), "utf8"));
const CLOUD_VECTORS = join(here, "../../../../cloud/test/vectors/sdk_wire_vectors.json");

/** decimal int64 string -> {hi, lo} (test helper; BigInt is fine in Node tests). */
function idParts(dec) {
  const v = BigInt.asUintN(64, BigInt(dec));
  return { hi: Number(v >> 32n), lo: Number(v & 0xffffffffn) };
}

// A stand-in for a native module: the same primitives behind ArrayBuffer in/out.
const ab = (u8) => u8.slice().buffer;
const mockNative = {
  x25519: (p, q) => ab(NC.scalarMult(new Uint8Array(p), new Uint8Array(q))),
  aesgcmSeal: (k, n, a, p) => ab(new NC.Gcm(new Uint8Array(k)).seal(new Uint8Array(n), new Uint8Array(a), new Uint8Array(p))),
  aesgcmOpen: (k, n, a, c) => { try { return ab(new NC.Gcm(new Uint8Array(k)).open(new Uint8Array(n), new Uint8Array(a), new Uint8Array(c))); } catch { return undefined; } },
  sha256: (d) => ab(NC.sha256(new Uint8Array(d))),
  hmacSha256: (k, d) => ab(NC.hmacSha256(new Uint8Array(k), new Uint8Array(d))),
  trng: (n) => ab(Uint8Array.from({ length: n }, (_, i) => (i * 31 + 7) & 255)),
};
const PROVIDERS = [["js", createJsCryptoProvider()], ["mock-native", createNativeCryptoProvider(mockNative)]];

function buildFrame(j) {
  const v = j.value;
  let value = null;
  if (j.kind === "request") value = { verb: v.verb, path: v.path, headers: v.headers.map(([key, value]) => ({ key, value })), body: hex(v.body_hex), end_body: v.end_body };
  else if (j.kind === "response") value = { status: v.status, headers: v.headers.map(([key, value]) => ({ key, value })), body: hex(v.body_hex), end_body: v.end_body };
  else if (j.kind === "body_chunk") value = { data: hex(v.data_hex), end_body: v.end_body };
  else if (j.kind === "reset") value = { code: v.code, reason: v.reason };
  return { stream_id: j.stream_id, kind: j.kind, value };
}

function frameToJson(fr) {
  const v = fr.value;
  const out = { stream_id: fr.stream_id, kind: fr.kind };
  if (fr.kind === "request") out.value = { verb: v.verb, path: v.path, headers: v.headers.map((h) => [h.key, h.value]), body_hex: toHex(v.body), end_body: v.end_body };
  else if (fr.kind === "response") out.value = { status: v.status, headers: v.headers.map((h) => [h.key, h.value]), body_hex: toHex(v.body), end_body: v.end_body };
  else if (fr.kind === "body_chunk") out.value = { data_hex: toHex(v.data), end_body: v.end_body };
  else if (fr.kind === "reset") out.value = { code: v.code, reason: v.reason };
  return out;
}

test("the copied vectors are the cloud project's and the SDK's files", () => {
  if (existsSync(CLOUD_VECTORS)) assert.equal(sha(readFileSync(CLOUD_VECTORS)), sha(readFileSync(join(here, "../vectors/sdk_wire_vectors.json"))));
  const sdkHs = join(SDK, "esp32/tests/vectors/device_handshake_transcript_v1.json");
  if (existsSync(sdkHs)) assert.equal(sha(readFileSync(sdkHs)), sha(readFileSync(join(here, "../vectors/device_handshake_transcript_v1.json"))));
});

for (const [pname, P] of PROVIDERS) {
  test(`[${pname}] Noise XX handshake reproduces device_handshake_transcript_v1.json (all cases)`, async () => {
    assert.equal(HS.noise_protocol, "Noise_XX_25519_AESGCM_SHA256");
    assert.ok(HS.cases.length >= 2);
    for (const c of HS.cases) {
      const e = { priv: hex(c.initiator_ephemeral_private_hex), pub: hex(c.initiator_ephemeral_public_hex) };
      const s = { priv: hex(c.initiator_static_private_hex), pub: hex(c.initiator_static_public_hex) };
      // public keys derive from the private keys through the provider too
      assert.equal(toHex(await P.x25519Base(e.priv)), c.initiator_ephemeral_public_hex);
      const ini = new NoiseXXInitiator(P, { e, s });
      const m1 = await ini.writeMessage1(hex(c.msg1_payload_hex));
      assert.equal(toHex(m1), c.msg1_wire_hex, `${c.name} msg1`);
      assert.equal(toHex(ini.handshakeHash), c.h1_hex, `${c.name} h1`);
      const p2 = await ini.readMessage2(hex(c.msg2_wire_hex));
      assert.equal(toHex(p2), c.msg2_payload_hex, `${c.name} msg2 payload (${c.msg2_wire_len} B msg2)`);
      assert.equal(toHex(ini.remoteStatic), c.responder_static_public_hex, `${c.name} rs`);
      assert.equal(toHex(ini.handshakeHash), c.h2_hex, `${c.name} h2`);
      const m3 = await ini.writeMessage3(hex(c.msg3_payload_hex));
      assert.equal(toHex(m3), c.msg3_wire_hex, `${c.name} msg3`);
      assert.equal(toHex(ini.handshakeHash), c.final_handshake_hash_hex, `${c.name} final h`);
      const [send, recv] = ini.split();
      const tc = c.transport_check;
      assert.equal(toHex(send.encryptWithAd(new Uint8Array(0), hex(tc.initiator_to_responder_plaintext_hex))), tc.initiator_to_responder_hex, `${c.name} i->r`);
      assert.equal(toHex(recv.decryptWithAd(new Uint8Array(0), hex(tc.responder_to_initiator_hex))), tc.responder_to_initiator_plaintext_hex, `${c.name} r->i`);
    }
  });

  test(`[${pname}] transport ciphertexts match the SDK's NoiseTransport with fixed keys and chunk ids`, () => {
    const T = W.transport;
    const send = new CipherState(P, hex(T.k_send_hex));
    const recv = new CipherState(P, hex(T.k_recv_hex));
    let next = T.first_chunk_id;
    const t = new NoiseTransport(send, recv, { chunkId: () => next++ });
    for (const s of T.steps) {
      let frames;
      const headers = (s.headers || []).map(([key, value]) => ({ key, value }));
      if (s.op === "start_stream") frames = t.httpRequest(s.verb, s.path, { service: s.service, headers, endBody: false }).frames;
      else if (s.op === "request") frames = t.httpRequest(s.verb, s.path, { body: hex(s.body_hex), service: s.service, headers }).frames;
      else if (s.op === "body_chunk") frames = t.bodyChunk(s.stream_id, hex(s.data_hex), { service: s.service, endBody: s.end_body });
      else if (s.op === "reset") frames = t.reset(s.stream_id, { service: s.service, reason: s.reason, code: s.code });
      assert.deepEqual(frames.map(sha), s.ciphertext_sha256, s.op + " " + (s.path || ""));
      if (s.ciphertext_hex) assert.deepEqual(frames.map(toHex), s.ciphertext_hex);
    }
    for (const r of T.inbound) {
      let got = null;
      for (const ct of r.ciphertext_hex) got = t.decryptFrame(hex(ct)) ?? got;
      if (r.frame.body_sha256) {
        assert.equal(got.value.status, r.frame.value.status);
        assert.equal(got.value.body.length, r.frame.body_len);
        assert.equal(sha(got.value.body), r.frame.body_sha256);
      } else {
        assert.deepEqual(frameToJson(got), r.frame);
      }
    }
  });
}

test("handshake rejects a tampered message 2, a low-order key and a short message", async () => {
  const P = createJsCryptoProvider();
  const c = HS.cases[0];
  const e = { priv: hex(c.initiator_ephemeral_private_hex), pub: hex(c.initiator_ephemeral_public_hex) };
  let ini = new NoiseXXInitiator(P, { e });
  await ini.writeMessage1(hex(c.msg1_payload_hex));
  const bad = hex(c.msg2_wire_hex); bad[40] ^= 1;
  await assert.rejects(ini.readMessage2(bad), NoiseProtocolError);
  await assert.rejects(ini.writeMessage3(), /dead/);
  ini = new NoiseXXInitiator(P, { e });
  await ini.writeMessage1();
  await assert.rejects(ini.readMessage2(new Uint8Array(96)), /low-order/);
  ini = new NoiseXXInitiator(P);
  await ini.writeMessage1();
  await assert.rejects(ini.readMessage2(new Uint8Array(10)), /too short/);
});

test("envelope encoding/decoding matches the SDK for every frame kind", () => {
  for (const c of W.envelope) {
    const fr = buildFrame(c.frame);
    const enc = E.encodeServiceFrame(fr);
    assert.equal(toHex(enc), c.service_frame_hex, JSON.stringify(c.frame).slice(0, 80));
    assert.equal(toHex(E.encodeServiceRequest(0, enc)), c.service_request_daemon_hex);
    assert.equal(toHex(E.encodeServiceRequest(6, enc)), c.service_request_gadget_hex);
    assert.equal(toHex(E.encodeServiceResponse(enc)), c.service_response_hex);
    assert.deepEqual(frameToJson(E.decodeServiceFrame(hex(c.service_frame_hex))), c.frame);
    const req = E.decodeServiceRequest(hex(c.service_request_gadget_hex));
    assert.equal(req.service, 6);
    assert.equal(toHex(req.payload), c.service_frame_hex);
    assert.equal(toHex(E.decodeServiceResponse(hex(c.service_response_hex))), c.service_frame_hex);
  }
});

test("framing matches the SDK: sizes 0..140000, extreme int64 chunk ids (no BigInt), reassembly", () => {
  for (const c of W.framing) {
    const payload = data(c.size, c.seed);
    const frames = encodeNoiseFrames(payload, idParts(c.chunk_id));
    assert.equal(frames.length, c.count);
    assert.deepEqual(frames.map(sha), c.sha256, `size ${c.size}`);
    if (c.frames_hex) assert.deepEqual(frames.map(toHex), c.frames_hex);
    const dec = new NoiseFrameDecoder();
    let whole = null;
    for (const f of [...frames].reverse()) whole = dec.decode(f) ?? whole;
    assert.equal(sha(whole), sha(payload));
  }
  const dec = new NoiseFrameDecoder();
  const [f] = encodeNoiseFrames(data(10, 0), 5);
  const two = encodeNoiseFrames(data(70000, 0), 6);
  assert.equal(dec.decode(two[0]), null);
  assert.throws(() => dec.decode(two[0]), /duplicate/);
  assert.throws(() => dec.decode(f), /poisoned/);
});

test("64-bit varints without BigInt round-trip like BigInt would", () => {
  const vals = ["0", "1", "127", "128", "300", "4294967295", "4294967296", "9007199254740991", "-1", "-2", "-9223372036854775808", "9223372036854775807", "81985529216486895"];
  for (const d of vals) {
    const p = idParts(d);
    const enc = varint64(p.hi, p.lo);
    // reference encoding with BigInt
    let v = BigInt.asUintN(64, BigInt(d)); const ref = [];
    for (;;) { const b = Number(v & 0x7fn); v >>= 7n; if (v) ref.push(b | 0x80); else { ref.push(b); break; } }
    assert.deepEqual([...enc], ref, d);
    const back = readVarint(enc, 0);
    assert.deepEqual({ hi: back.hi, lo: back.lo }, p, d);
    if (Math.abs(Number(d)) <= Number.MAX_SAFE_INTEGER) assert.deepEqual(int64Parts(Number(d)), p, `int64Parts ${d}`);
  }
  assert.throws(() => readVarint(Uint8Array.from([0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0x02]), 0), /malformed/);
});

test("control messages are <u32 LE length> + compact JSON like the SDK's encode_message", () => {
  for (const c of W.control_messages) assert.equal(toHex(encodeMessage(c.message)), c.encoded_hex);
  const d = new MessageDecoder();
  const m = encodeMessage({ type: "res", id: "x", ok: true, t: "日本語" });
  assert.deepEqual(d.feed(m.subarray(0, 5)), []);
  assert.deepEqual(d.feed(m.subarray(5)), [{ type: "res", id: "x", ok: true, t: "日本語" }]);
});

test("mock-native provider is reported as native and uses the TRNG", () => {
  const P = createNativeCryptoProvider(mockNative);
  assert.equal(P.name, "native");
  assert.equal(P.rngSource, "trng");
  const J = createJsCryptoProvider();
  assert.equal(J.name, "js");
  assert.equal(J.rngSource, "fallback-weak");
  assert.throws(() => P.aesgcmDecrypt(new Uint8Array(32), new Uint8Array(12), new Uint8Array(0), new Uint8Array(20)), /authentication/);
});
