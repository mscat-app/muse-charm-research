// JS Noise / envelope / framing / transport against the SDK, byte for byte.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { createHash } from "node:crypto";
import * as N from "../../src/noise.js";
import { encodeMessage } from "../../src/link.js";

const here = dirname(fileURLToPath(import.meta.url));
const SDK = process.env.MUSE_SDK_DIR || join(here, "../../../../third_party/muse-gadget-sdk");
const hex = (h) => Uint8Array.from(h.match(/../g) || [], (x) => parseInt(x, 16));
const toHex = (b) => Buffer.from(b).toString("hex");
const sha = (b) => createHash("sha256").update(b).digest("hex");
const data = (n, seed) => Uint8Array.from({ length: n }, (_, i) => (i * 7 + seed) % 251);
const W = JSON.parse(readFileSync(join(here, "../vectors/sdk_wire_vectors.json"), "utf8"));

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

test("Noise XX handshake reproduces device_handshake_transcript_v1.json (all cases)", async () => {
  const path = join(SDK, "esp32/tests/vectors/device_handshake_transcript_v1.json");
  const v = JSON.parse(readFileSync(path, "utf8"));
  assert.equal(v.noise_protocol, "Noise_XX_25519_AESGCM_SHA256");
  assert.ok(v.cases.length >= 2);
  for (const c of v.cases) {
    const e = await N.importKeyPair(hex(c.initiator_ephemeral_private_hex), hex(c.initiator_ephemeral_public_hex));
    const s = await N.importKeyPair(hex(c.initiator_static_private_hex), hex(c.initiator_static_public_hex));
    const ini = new N.NoiseXXInitiator({ e, s });
    await ini.initialize();
    const m1 = await ini.writeMessage1(hex(c.msg1_payload_hex));
    assert.equal(toHex(m1), c.msg1_wire_hex, `${c.name} msg1`);
    assert.equal(toHex(ini.handshakeHash), c.h1_hex, `${c.name} h1`);
    const p2 = await ini.readMessage2(hex(c.msg2_wire_hex));
    assert.equal(toHex(p2), c.msg2_payload_hex, `${c.name} msg2 payload`);
    assert.equal(toHex(ini.rs), c.responder_static_public_hex, `${c.name} rs`);
    assert.equal(toHex(ini.handshakeHash), c.h2_hex, `${c.name} h2`);
    const m3 = await ini.writeMessage3(hex(c.msg3_payload_hex));
    assert.equal(toHex(m3), c.msg3_wire_hex, `${c.name} msg3`);
    assert.equal(toHex(ini.handshakeHash), c.final_handshake_hash_hex, `${c.name} final h`);
    const [send, recv] = await ini.split();
    const tc = c.transport_check;
    const out = await send.encryptWithAd(new Uint8Array(0), hex(tc.initiator_to_responder_plaintext_hex));
    assert.equal(toHex(out), tc.initiator_to_responder_hex, `${c.name} i->r`);
    const back = await recv.decryptWithAd(new Uint8Array(0), hex(tc.responder_to_initiator_hex));
    assert.equal(toHex(back), tc.responder_to_initiator_plaintext_hex, `${c.name} r->i`);
  }
});

test("handshake rejects a tampered message 2 and a low-order key", async () => {
  const v = JSON.parse(readFileSync(join(SDK, "esp32/tests/vectors/device_handshake_transcript_v1.json"), "utf8"));
  const c = v.cases[0];
  const e = await N.importKeyPair(hex(c.initiator_ephemeral_private_hex), hex(c.initiator_ephemeral_public_hex));
  let ini = new N.NoiseXXInitiator({ e });
  await ini.initialize();
  await ini.writeMessage1(hex(c.msg1_payload_hex));
  const bad = hex(c.msg2_wire_hex); bad[40] ^= 1;
  await assert.rejects(ini.readMessage2(bad), N.NoiseProtocolError);
  await assert.rejects(ini.writeMessage3(), /dead/);
  ini = new N.NoiseXXInitiator({ e });
  await ini.initialize();
  await ini.writeMessage1();
  await assert.rejects(ini.readMessage2(new Uint8Array(96)), /low-order/);
  ini = new N.NoiseXXInitiator();
  await ini.initialize();
  await ini.writeMessage1();
  await assert.rejects(ini.readMessage2(new Uint8Array(10)), /too short/);
});

test("envelope encoding/decoding matches the SDK for every frame kind", () => {
  for (const c of W.envelope) {
    const fr = buildFrame(c.frame);
    const enc = N.encodeServiceFrame(fr);
    assert.equal(toHex(enc), c.service_frame_hex, JSON.stringify(c.frame).slice(0, 80));
    assert.equal(toHex(N.encodeServiceRequest(0, enc)), c.service_request_daemon_hex);
    assert.equal(toHex(N.encodeServiceRequest(6, enc)), c.service_request_gadget_hex);
    assert.equal(toHex(N.encodeServiceResponse(enc)), c.service_response_hex);
    // and back
    const dec = N.decodeServiceFrame(hex(c.service_frame_hex));
    assert.deepEqual(frameToJson(dec), c.frame);
    const req = N.decodeServiceRequest(hex(c.service_request_gadget_hex));
    assert.equal(req.service, 6);
    assert.equal(toHex(req.payload), c.service_frame_hex);
    assert.equal(toHex(N.decodeServiceResponse(hex(c.service_response_hex))), c.service_frame_hex);
  }
});

test("framing matches the SDK: sizes 0..140000, extreme chunk ids, reassembly", () => {
  for (const c of W.framing) {
    const payload = data(c.size, c.seed);
    const frames = N.encodeNoiseFrames(payload, BigInt(c.chunk_id));
    assert.equal(frames.length, c.count);
    assert.deepEqual(frames.map(sha), c.sha256, `size ${c.size}`);
    if (c.frames_hex) assert.deepEqual(frames.map(toHex), c.frames_hex);
    const dec = new N.NoiseFrameDecoder();
    let whole = null;
    for (const f of [...frames].reverse()) whole = dec.decode(f) ?? whole;
    assert.equal(sha(whole), sha(payload));
  }
  const dec = new N.NoiseFrameDecoder();
  const [f] = N.encodeNoiseFrames(data(10, 0), 5n);
  const two = N.encodeNoiseFrames(data(70000, 0), 6n);
  assert.equal(dec.decode(two[0]), null);
  assert.throws(() => dec.decode(two[0]), /duplicate/);
  assert.throws(() => dec.decode(f), /poisoned/);
});

test("transport ciphertexts match the SDK's NoiseTransport with fixed keys and chunk ids", async () => {
  const T = W.transport;
  const send = new N.CipherState(); await send.initializeKey(hex(T.k_send_hex));
  const recv = new N.CipherState(); await recv.initializeKey(hex(T.k_recv_hex));
  let next = BigInt(T.first_chunk_id);
  const t = new N.NoiseTransport(send, recv, { chunkId: () => next++ });
  for (const s of T.steps) {
    let frames;
    const headers = (s.headers || []).map(([key, value]) => ({ key, value }));
    if (s.op === "start_stream") frames = await t.httpRequest(s.verb, s.path, { service: s.service, headers, endBody: false }).frames;
    else if (s.op === "request") frames = await t.httpRequest(s.verb, s.path, { body: hex(s.body_hex), service: s.service, headers }).frames;
    else if (s.op === "body_chunk") frames = await t.bodyChunk(s.stream_id, hex(s.data_hex), { service: s.service, endBody: s.end_body });
    else if (s.op === "reset") frames = await t.reset(s.stream_id, { service: s.service, reason: s.reason, code: s.code });
    assert.deepEqual(frames.map(sha), s.ciphertext_sha256, s.op + " " + (s.path || ""));
    if (s.ciphertext_hex) assert.deepEqual(frames.map(toHex), s.ciphertext_hex);
  }
  for (const r of T.inbound) {
    let got = null;
    for (const ct of r.ciphertext_hex) got = (await t.decryptFrame(hex(ct))) ?? got;
    if (r.frame.body_sha256) {
      assert.equal(got.value.status, r.frame.value.status);
      assert.equal(got.value.body.length, r.frame.body_len);
      assert.equal(sha(got.value.body), r.frame.body_sha256);
    } else {
      assert.deepEqual(frameToJson(got), r.frame);
    }
  }
});

test("control messages are <u32 LE length> + compact JSON like the SDK's encode_message", () => {
  for (const c of W.control_messages) assert.equal(toHex(encodeMessage(c.message)), c.encoded_hex);
});

test("SDK device_key_known_answer vectors are not used by this client (no device-key auth)", () => {
  // The relay authenticates with the VM bearer on the upgrade, as linux link_client.py
  // does; msg1/msg3 payloads are empty. The device-key proofs (esp32 PrivateAuth) don't apply.
  const v = JSON.parse(readFileSync(join(SDK, "esp32/tests/vectors/device_key_known_answer.json"), "utf8"));
  assert.ok(v.cases.length > 0);
});
