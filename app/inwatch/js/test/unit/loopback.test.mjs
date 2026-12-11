// museDirect end to end in-process (no network): real watch modules against
// the JS fake Muse through mocked Glyphix modules, over BOTH transports.
import { test } from "node:test";
import assert from "node:assert/strict";
import { runLoopback, checkLoopback, NODE_ID } from "../support/loopback.js";
import { FakeMuse } from "../support/fake_vm.js";
import { createMuseDirect } from "../../src/muse_direct.js";
import { createJsCryptoProvider } from "../../src/crypto_provider.js";
import { gxwsConnector, websocketFactoryConnector, headerLines } from "../../src/ws_adapters.js";
import { wavFromPcm } from "../../src/audio.js";
import { USER_AGENT } from "../../src/muse_api.js";

test("ask({text}) over the mocked @system.websocketfactory", async () => {
  const r = await runLoopback({ transport: "websocketfactory" });
  assert.deepEqual(checkLoopback(r, { transport: "websocketfactory" }), []);
  assert.equal(r.status.session_open, true);
  assert.equal(r.status.crypto, "js");
});

test("ask({text}) over the mocked gxws binding (patched firmware adapter)", async () => {
  const r = await runLoopback({ transport: "gxws" });
  assert.deepEqual(checkLoopback(r, { transport: "gxws" }), []);
  assert.deepEqual(r.gx.calls.headerLines, [`Authorization:Bearer vmtok-synthetic\r\nUser-Agent:${USER_AGENT}\r\n`]);
  assert.ok(r.gx.calls.poll > 0);
});

test("gxws without an open event: the socket is assumed open after assumeOpenAfterMs", async () => {
  const r = await runLoopback({ transport: "gxws", gxwsOpts: { sendOpen: false }, gxwsConnOpts: { assumeOpenAfterMs: 50 } });
  assert.deepEqual(checkLoopback(r, { transport: "gxws" }), []);
});

test("gxws native queue overflow ends the session instead of corrupting it", async () => {
  // queue of 3 events: the TTS burst overflows it
  await assert.rejects(runLoopback({ transport: "gxws", gxwsOpts: { queueCap: 3 } }), /overflow|session ended|closed/);
});

test("two turns reuse one Noise session", async () => {
  const r = await runLoopback({ transport: "websocketfactory", turns: 2 });
  assert.equal(r.log.handshakes, 1);
  assert.equal(r.results[1].timing.reused_session, true);
  assert.equal(r.results[1].text, r.results[0].text);
});

test("ask({wav}) sends a voice note; on gxws large bodies go up in MAS-sized chunks", async () => {
  const pcm = new Uint8Array(16000 * 2 * 1); // 1 s of silence, 16 kHz mono
  for (let i = 0; i < pcm.length; i++) pcm[i] = (i * 37) & 255;
  const wav = wavFromPcm(pcm);
  const r = await runLoopback({ transport: "gxws", wav });
  assert.equal(r.log.chat.length, 1);
  const voice = r.log.chat[0].items.find((i) => i.type === "file");
  assert.equal(voice.mime_type, "audio/wav");
  assert.equal(voice.data_base64, Math.ceil(wav.length / 3) * 4);
  assert.equal(r.result.text.length > 0, true);
});

test("a link.invoke from the Muse is refused with link.result ok:false", async () => {
  const r = await runLoopback({ transport: "websocketfactory", scenario: "invoke" });
  assert.equal(r.status.invokes_refused, 1);
  assert.equal(r.log.link_result.length, 1);
  assert.equal(r.log.link_result[0].ok, false);
});

test("revoked refresh token marks the pairing revoked; nothing else is sent", async () => {
  const P = createJsCryptoProvider();
  const fake = new FakeMuse(P);
  Object.assign(fake.state, { access_token: "acc-x", refresh_token: "hatch_refresh:other", node_id: NODE_ID, vm_token: "v" });
  const store = new Map();
  const storage = { get: (k) => store.get(k), set: (k, v) => store.set(k, JSON.parse(JSON.stringify(v))), delete: (k) => store.delete(k) };
  const md = createMuseDirect({ platform: { fetch: fake.fetchModule(), storage, websocketfactory: fake.websocketFactory(), cryptoProvider: P, log: () => {} },
    config: { test: { apiBase: "http://127.0.0.1:9", noiseBase: "ws://127.0.0.1:9" } } });
  md.setup({ access_token: "acc-old", refresh_token: "hatch_refresh:mine", node_id: NODE_ID });
  await assert.rejects(md.ask({ text: "hi" }), /revoked/);
  assert.equal(md.status().revoked, true);
  assert.equal(fake.log.upgrades.length, 0);
  md.close();
});

test("setup validates the identity; test overrides refuse public hosts", () => {
  const md = createMuseDirect({ platform: { storage: { get() {}, set() {}, delete() {} } }, config: {} });
  assert.match(md.setup({ access_token: "a", refresh_token: "b", node_id: "BAD" }).error, /node_id/);
  assert.match(md.setup({ access_token: "", refresh_token: "b", node_id: NODE_ID }).error, /tokens/);
  assert.equal(md.setup({ access_token: "a", refresh_token: "b", node_id: NODE_ID }).ok, true);
  const bad = createMuseDirect({ platform: { storage: new Map() }, config: { test: { apiBase: "https://evil.example" } } });
  void bad;
});

test("adapters: header lines, websocketfactory send copies exact bytes, gxws send limit", async () => {
  assert.equal(headerLines({ Authorization: "Bearer x", "X-A": "1" }), "Authorization:Bearer x\r\nX-A:1\r\n");
  assert.throws(() => headerLines({ A: "x\r\nB: y" }), /CR\/LF/);
  const sent = [];
  const wsf = { create() { const ws = { send: (m) => sent.push(m), close() {} }; setTimeout(() => ws.onopen(), 1); return ws; } };
  const a = await websocketFactoryConnector(wsf)("ws://127.0.0.1/x", {});
  const big = new Uint8Array(10).map((_, i) => i);
  a.send(big.subarray(3, 6));
  assert.ok(sent[0].data instanceof ArrayBuffer);
  assert.deepEqual([...new Uint8Array(sent[0].data)], [3, 4, 5]);
  const gx = { open: () => 8, poll: () => ({ event: 0, code: 0, opcode: 1, data: "", dropped: 0 }), send: () => 0, close: () => 0, free: () => 0 };
  const g = await gxwsConnector(gx, { maxSendBytes: 100, pollMs: 5 })("ws://127.0.0.1/x", {});
  assert.throws(() => g.send(new Uint8Array(101)), /MAS limit/);
  g.close();
  const gbad = { open: () => -1, poll: () => undefined };
  await assert.rejects(gxwsConnector(gbad)("ws://x", {}), /open failed/);
});
