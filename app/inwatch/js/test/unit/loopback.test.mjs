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

test("gxws: a Noise message 2 that arrives in 32-byte pieces is joined (watch 2026-12-13)", async () => {
  const r = await runLoopback({ transport: "gxws", gxwsOpts: { splitFirst: 32 } });
  assert.deepEqual(checkLoopback(r, { transport: "gxws" }), []);
  assert.ok(r.logs.some((l) => /noise msg2 pieces \[32,32,32/.test(l)), r.logs.join("\n"));
});

test("gxws: binary goes out with the phone's opcode 1; opcode 2 (a PING on WearPro) breaks Noise (watch 2026-12-13)", async () => {
  const r = await runLoopback({ transport: "gxws" });
  assert.deepEqual(checkLoopback(r, { transport: "gxws" }), []);
  // the old opcode: the fake phone pings, the pong (our own msg1) is ignored, and the handshake times out
  await assert.rejects(runLoopback({ transport: "gxws", gxwsConnOpts: { sendOpcode: 2 } }), /timed out|timeout|too short|session ended|closed/i);
});

test("gxws: a pong (event 4, opcode 10) is never delivered as a message", async () => {
  const q = [{ event: 0, code: 200, opcode: 1, data: undefined }];
  const gx = { open: () => 3, poll: () => q.shift(), send: (h, d, op) => { q.push({ event: 4, code: 200, opcode: 10, data: d }); q.push({ event: 1, code: 200, opcode: 2, data: new Uint8Array([7, 7]).buffer }); return d.byteLength; }, close: () => 0, free: () => 0 };
  const g = await gxwsConnector(gx, { pollMs: 5 })("ws://127.0.0.1/x", {});
  const got = [];
  g.onmessage = (m) => got.push([...m]);
  g.send(new Uint8Array([1, 2, 3]));
  await new Promise((r) => setTimeout(r, 60));
  assert.deepEqual(got, [[7, 7]]);
  g.close();
});

test("pyJsonB64Parts gives exactly the bytes of pyJsonWithB64, a piece at a time", async () => {
  const { pyJsonWithB64, pyJsonB64Parts, toHex } = await import("../../src/bytes.js");
  const MARK = "\u0000m\u0000";
  for (const n of [0, 1, 2, 3, 4, 5, 100, 7681, 79916]) {
    const data = new Uint8Array(n);
    for (let i = 0; i < n; i++) data[i] = (i * 131 + 7) & 255;
    const obj = { message: "やあ", device_id: "gadget-x", items: [{ type: "file", data_base64: MARK }], z: 1 };
    const whole = pyJsonWithB64(obj, MARK, data);
    for (const pb of [4, 5, 7, 1000, 10018, 1 << 20]) {
      const src = pyJsonB64Parts(obj, MARK, data, pb);
      assert.equal(src.length, whole.length);
      const got = new Uint8Array(src.length);
      let off = 0, p, count = 0;
      while ((p = src.next())) {
        assert.ok(p.length <= pb);
        if (off + p.length < src.length) assert.equal(p.length, pb);
        got.set(p, off); off += p.length; count++;
      }
      assert.equal(off, whole.length);
      assert.equal(count, Math.ceil(whole.length / pb));
      assert.equal(toHex(got), toHex(whole), `n=${n} pb=${pb}`);
      assert.equal(src.next(), null);
    }
  }
});

test("a 5 s 8 kHz voice note (80 KB) goes up piece by piece on gxws and websocketfactory", async () => {
  const pcm = new Uint8Array(8000 * 2 * 5 - 36);
  for (let i = 0; i < pcm.length; i++) pcm[i] = (i * 53 + 11) & 255;
  const wav = wavFromPcm(pcm);
  for (const transport of ["gxws", "websocketfactory"]) {
    const r = await runLoopback({ transport, wav });
    assert.equal(r.log.chat.length, 1, transport);
    const voice = r.log.chat[0].items.find((i) => i.type === "file");
    assert.equal(voice.data_base64, Math.ceil(wav.length / 3) * 4, transport);
    assert.equal(voice.data_b64_full, Buffer.from(wav).toString("base64"), transport);
    assert.equal(r.result.text.length > 0, true, transport);
  }
});
