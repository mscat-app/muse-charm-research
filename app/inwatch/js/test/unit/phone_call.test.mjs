// The phone script's call probe (phone/muse_phone_tail.js runCall): a vend with call:true asks the question in
// a realtime voice call; the reply voice goes to the watch as 8 kHz WAV pieces with the voice-note messages.
// A call that is not live falls back to the voice-note turn; a sleeping Muse is held as before.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import { randomBytes } from "node:crypto";
import { FakeMuse, REPLY_TEXT, CALL_REPLY_TEXT, CALL_HEARD_TEXT, CALL_THREAD_ID, VM_ID, syntheticMp3 } from "../support/fake_vm.js";
import { createJsCryptoProvider } from "../../src/crypto_provider.js";
import { wavFromPcm } from "../../src/audio.js";

const here = dirname(fileURLToPath(import.meta.url));
const LIB = readFileSync(join(here, "../../dist/musedirect.iife.js"), "utf8");
const TAIL = readFileSync(join(here, "../../../../phone/muse_phone_tail.js"), "utf8");
const NODE_ID = "gadget-a1b2c3";
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

function phoneWorld(opts = {}) {
  const P = createJsCryptoProvider({ x25519Slice: 64 });
  const fake = new FakeMuse(P, { mp3: syntheticMp3(30), scenario: "normal" });
  Object.assign(fake.state, { access_token: "acc-initial", refresh_token: "hatch_refresh:ref-initial", node_id: NODE_ID, vm_token: "vmtok-synthetic" }, opts.state || {});
  const routes = {}, toWatch = [], all = [], logs = [], pushes = [];
  const fs = new Map();
  const ab = (u8) => u8.buffer.slice(u8.byteOffset, u8.byteOffset + u8.byteLength);
  const mods = {
    "@system.server": { create: () => ({ route: (n, f) => { routes[n] = f; } }) },
    "@system.messageChannel": { send: (o) => { const m = JSON.parse(o.message); toWatch.push(m); all.push(m); return Promise.resolve({ code: 200 }); } },
    "@system.fetch": fake.fetchModule(),
    "@system.websocketfactory": fake.websocketFactory(),
    "@system.file": {
      read: ({ uri }) => fs.has(uri) ? Promise.resolve(ab(fs.get(uri))) : Promise.reject({ code: 301, message: "no file" }),
      write: ({ uri, data }) => { fs.set(uri, new Uint8Array(data.slice(0))); return Promise.resolve(); },
    },
    "@system.filetrans": { push: (o) => { pushes.push(o); return Promise.resolve({ code: 200 }); } },
    "@system.cipher": { rsaSync: () => randomBytes(128).toString("base64") },
    "@system.storage": null,
  };
  const ctx = {
    console: { log: () => {} }, setTimeout, clearTimeout, setInterval, clearInterval, Date, Math, JSON, Promise,
    Uint8Array, Uint16Array, Int16Array, Uint32Array, Int32Array, DataView, ArrayBuffer, Error, TypeError, RangeError, Object, Array, String, Number, Map, Set, Symbol, RegExp, Boolean, parseInt, isNaN,
    require: (n) => { if (!(n in mods)) throw new Error("invalid module " + n); return mods[n]; },
    __MUSE_PHONE_TEST__: { log: (l) => logs.push(l), pieceFiles: 64, holdMs: opts.holdMs || 3000, wakeSteps: [50, 100, 200], wakePauseMs: 50,
      config: { turnTimeoutMs: 20000, linkIdleMs: 300, test: { apiBase: "http://127.0.0.1:9", noiseBase: "ws://127.0.0.1:9" } } },
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(LIB + "\n" + TAIL + "\n;globalThis.MusePhone = MusePhone;", ctx, { filename: "server.jsc" });
  const send = (o) => routes["server-msg"](JSON.stringify(o));
  const next = async (t, ms = 15000, pred = () => true) => {
    const t0 = Date.now();
    for (;;) {
      const i = toWatch.findIndex((m) => m.t === t && pred(m));
      if (i >= 0) return toWatch.splice(i, 1)[0];
      if (Date.now() - t0 > ms) throw new Error("no " + t + " from the phone; got " + JSON.stringify(toWatch.map((m) => m.t)) + "\n" + logs.join("\n"));
      await wait(5);
    }
  };
  return { fake, toWatch, all, logs, pushes, fs, send, next };
}
const IDENT = { access_token: "acc-initial", refresh_token: "hatch_refresh:ref-initial", node_id: NODE_ID, access_token_saved_at: Math.floor(Date.now() / 1000) };
const RAND = Buffer.from(randomBytes(32)).toString("base64");
async function paired(w) {
  await w.next("status");
  w.send({ t: "ident", id: IDENT, rand: RAND });
  await w.next("ident_ok");
}
// the watch's recording: 8 kHz 16-bit mono, sent in base64 parts, then vend with call:true
function callVoice(w, id, ms = 2000) {
  const n = ms * 8, pcm = new Uint8Array(n * 2);
  for (let i = 0; i < n; i++) { const v = Math.round(5000 * Math.sin(i / 6)); pcm[2 * i] = v & 255; pcm[2 * i + 1] = (v >> 8) & 255; }
  const wav = wavFromPcm(pcm, { rate: 8000 });
  const PART = 3000, parts = Math.ceil(wav.length / PART);
  w.send({ t: "vstart", id, rate: 8000, bytes: wav.length, parts });
  for (let i = 0; i < parts; i++) w.send({ t: "vpart", id, i, b64: Buffer.from(wav.subarray(i * PART, (i + 1) * PART)).toString("base64") });
  w.send({ t: "vend", id, call: true });
  return wav;
}
async function pieces(w, id) {
  const out = [];
  for (;;) { const p = await w.next("audio_part", 20000, (m) => m.id === id); out.push(p); if (p.last) break; }
  return out;
}
function noSecrets(w) {
  const all = w.logs.join("\n");
  for (const s of [CALL_REPLY_TEXT, CALL_HEARD_TEXT, VM_ID, "vmtok-synthetic", "acc-initial", "ref-initial", "sess-fake-1", CALL_THREAD_ID]) assert.ok(!all.includes(s), "the log has no " + s);
  for (const c of w.fake.log.calls) assert.ok(!all.includes(c.query_call_id), "the log has no whole call id");
}

test("phone call: vend call:true -> thinking, answer_text, 8 kHz WAV pieces that add up to the reply, answer", async () => {
  const w = phoneWorld({ state: { callReplyMs: 7000 } });
  await paired(w);
  callVoice(w, "c1");
  await w.next("thinking", 15000, (m) => m.id === "c1");
  const tx = await w.next("answer_text", 20000, (m) => m.id === "c1");
  assert.equal(tx.text, CALL_REPLY_TEXT); assert.equal(tx.heard, "");
  const ps = await pieces(w, "c1");
  const a = await w.next("answer", 20000, (m) => m.id === "c1");
  assert.equal(a.text, CALL_REPLY_TEXT); assert.equal(a.audio, true); assert.equal(a.pieces, true); assert.equal(a.heard, "");
  // the order the watch sees: thinking first; answer_text as soon as the whole transcript is in (here after
  // most of the audio, as the fake sends it), before answer; the last piece after answer (as for a voice note)
  const order = w.all.filter((m) => m.id === "c1").map((m) => m.t);
  assert.equal(order[0], "thinking");
  assert.ok(order.indexOf("answer_text") < order.indexOf("answer"), order.join(","));
  assert.equal(order.filter((t) => t === "answer_text").length, 1);
  // pieces: WAV files of 8 kHz 16-bit mono, pushed as files, k = 0, 1, ...; ~1.5 s, then ~3 s
  assert.ok(ps.length >= 3, ps.length + " pieces");
  let samples = 0, ms = 0;
  ps.forEach((p, i) => {
    assert.equal(p.k, i);
    assert.equal(p.uri, "internal://files/muse_call_p" + i + ".wav");
    assert.equal(p.pause, 0); assert.equal(p.drop, 0);
    assert.equal(p.last, i === ps.length - 1);
    const f = Buffer.from(w.fs.get(p.uri));
    assert.equal(f.length, p.bytes);
    assert.equal(f.toString("latin1", 0, 4), "RIFF"); assert.equal(f.toString("latin1", 8, 12), "WAVE");
    assert.equal(f.readUInt16LE(22), 1, "mono"); assert.equal(f.readUInt32LE(24), 8000, "8 kHz"); assert.equal(f.readUInt16LE(34), 16, "16-bit");
    const n = f.readUInt32LE(40) / 2;
    assert.equal(Math.round(n / 8), p.ms);
    samples += n; ms += p.ms;
    assert.ok(w.pushes.some((x) => x.local === p.uri && x.remote === p.uri), "pushed with filetrans");
  });
  assert.equal(ps[0].ms, 1500, "the first piece is 1.5 s");
  for (const p of ps.slice(1, -1)) assert.equal(p.ms, 3000, "then 3 s pieces");
  assert.ok(Math.abs(samples - 7000 * 8) <= 7000 * 8 * 0.05, `${samples} samples at 8 kHz for 7 s of reply`);
  assert.ok(Math.abs(a.ms - 7000) <= 350, "answer ms " + a.ms);
  // the tone came through the low-pass (440 Hz, amplitude 8000 -> rms ~5657) in a middle piece
  const mid = Buffer.from(w.fs.get(ps[1].uri));
  let sq = 0; const mn = (mid.length - 44) / 2;
  for (let i = 0; i < mn; i++) { const v = mid.readInt16LE(44 + 2 * i); sq += v * v; }
  const rms = Math.sqrt(sq / mn);
  assert.ok(rms > 5000 && rms < 6300, "rms " + rms.toFixed(0));
  // it was a call, not a voice note; the end-call went out; the log has the timings and no secrets
  assert.equal(w.fake.log.chat.length, 0, "no /chat/stream");
  assert.equal(w.fake.log.calls.length, 1);
  assert.equal(w.fake.log.endCalls.length, 1);
  await wait(50);
  const L = w.logs.join("\n");
  assert.match(L, /call c1: opened in \d+ ms .*first server event after \d+ ms/);
  assert.match(L, /call c1: first reply audio \d+ ms after the last speech sample went up/);
  assert.match(L, /call c1: \d+ pieces \(\d+ ms at 8 kHz\), ended \(reply_done\), end-call confirmed \(HTTP 200\)/);
  noSecrets(w);
  // busy is over: a normal question goes through afterwards
  w.send({ t: "text", id: "t2", text: "つぎ" });
  assert.equal((await w.next("answer", 20000, (m) => m.id === "t2")).text, REPLY_TEXT);
});

test("phone call: refused (HTTP 403) -> logged, then the same recording is answered as a voice note", async () => {
  const w = phoneWorld({ state: { callMode: "refuse" } });
  await paired(w);
  const wav = callVoice(w, "c2", 1000);
  const tx = await w.next("answer_text", 20000, (m) => m.id === "c2");
  assert.equal(tx.text, REPLY_TEXT, "the voice-note answer");
  const a = await w.next("answer", 20000, (m) => m.id === "c2");
  assert.equal(a.text, REPLY_TEXT); assert.equal(a.audio, true);
  const p = await w.next("audio_part", 20000, (m) => m.id === "c2");
  assert.equal(p.uri, "internal://files/muse_reply_p0.mp3");
  assert.equal(w.fake.log.endCalls.length, 1, "the refused call still got its end-call");
  const item = (w.fake.log.chat[0].items || []).find((x) => x.data_b64_full);
  assert.equal(item.data_b64_full, Buffer.from(wav).toString("base64"), "the voice note is the watch's recording");
  assert.ok(w.logs.some((l) => /call c2 not live: .*HTTP 403.*asking as a voice note/.test(l)), "the refusal is logged with its status");
  noSecrets(w);
});

test("phone call: Muse asleep -> the call does not open, the question is held as before and answered when Muse wakes", async () => {
  const w = phoneWorld({ state: { asleep: "all", asleepCode: 13 } });
  await paired(w);
  callVoice(w, "c3", 1000);
  const e = await w.next("error", 15000, (m) => m.id === "c3");
  assert.equal(e.asleep, true); assert.equal(e.held, true);
  assert.equal(w.fake.log.calls.length, 0);
  assert.ok(w.logs.some((l) => /call c3 not live: .*\(Muse asleep\)/.test(l)));
  await wait(300);
  w.fake.state.asleep = false;                 // somebody spoke in the Muse app
  const aw = await w.next("awake", 15000);
  assert.equal(aw.id, "c3");
  assert.equal((await w.next("answer_text", 20000, (m) => m.id === "c3")).text, REPLY_TEXT, "the held question is asked again as a voice note");
});
