// 9.1.24 (topic C, private_notes): Muse asleep -> the question
// is held and asked again when Muse wakes; nudges are counted; a frozen script is noticed.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";
import { randomBytes } from "node:crypto";
import { FakeMuse, REPLY_TEXT, syntheticMp3 } from "../support/fake_vm.js";
import { createJsCryptoProvider } from "../../src/crypto_provider.js";
import { wavFromPcm } from "../../src/audio.js";
const here = dirname(fileURLToPath(import.meta.url));
const LIB = readFileSync(join(here, "../../dist/musedirect.iife.js"), "utf8");
const TAIL = readFileSync(join(here, "../../../../phone/muse_phone_tail.js"), "utf8");
const NODE_ID = "gadget-a1b2c3";
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

function phoneWorld(opts = {}) {
  const P = createJsCryptoProvider({ x25519Slice: 64 });
  const fake = new FakeMuse(P, { mp3: syntheticMp3(opts.mp3Frames || 30), scenario: "normal" });
  fake.state.access_token = "acc-initial";
  fake.state.refresh_token = "hatch_refresh:ref-initial";
  fake.state.node_id = NODE_ID;
  fake.state.vm_token = "vmtok-synthetic";
  const sleep = { on: !!opts.asleep, refused: 0 };
  const realWsf = fake.websocketFactory();
  // a sleeping Muse: the upgrade is refused, which WearPro's socket reports as error 13
  const wsf = { create(o) {
    if (!sleep.on) return realWsf.create(o);
    sleep.refused++;
    const ws = { onopen: null, onmessage: null, onclose: null, onerror: null, send() {}, close() {} };
    setTimeout(() => { if (ws.onerror) ws.onerror({ code: 13, reason: "Permission denied" }); }, 2);
    return ws;
  } };
  const clock = { off: 0 };
  class FDate extends Date { static now() { return Date.now() + clock.off; } }
  const routes = {}, toWatch = [], logs = [], pushes = [];
  const fs = opts.files instanceof Map ? new Map(opts.files) : new Map(), writes = {};
  const ab = (u8) => u8.buffer.slice(u8.byteOffset, u8.byteOffset + u8.byteLength);
  const mods = {
    "@system.server": { create: () => ({ route: (n, f) => { routes[n] = f; } }) },
    "@system.messageChannel": { send: (o) => { toWatch.push(JSON.parse(o.message)); return Promise.resolve({ code: 200 }); } },
    "@system.fetch": fake.fetchModule(),
    "@system.websocketfactory": wsf,
    "@system.file": {
      read: ({ uri }) => fs.has(uri) ? Promise.resolve(ab(fs.get(uri))) : Promise.reject({ code: 301, message: "no file" }),
      write: ({ uri, data }) => {
        const u8 = new Uint8Array(data.slice(0));
        // 9.1.25 review 2: opts.writeDelay(uri, n) -> ms: a write that lands late (n counts writes per uri)
        writes[uri] = (writes[uri] || 0) + 1;
        const d = opts.writeDelay ? opts.writeDelay(uri, writes[uri]) : 0;
        if (d > 0) return new Promise((r) => setTimeout(() => { fs.set(uri, u8); r(); }, d));
        fs.set(uri, u8); return Promise.resolve();
      },
    },
    "@system.filetrans": { push: (o) => { pushes.push(o); return Promise.resolve({ code: 200 }); } },
    "@system.cipher": { rsaSync: () => randomBytes(128).toString("base64") },
    "@system.storage": null,
  };
  const ctx = {
    console: { log: () => {} }, setTimeout, clearTimeout, setInterval, clearInterval, Date: FDate, Math, JSON, Promise,
    Uint8Array, Uint16Array, Int16Array, Uint32Array, Int32Array, DataView, ArrayBuffer, Error, TypeError, RangeError, Object, Array, String, Number, Map, Set, Symbol, RegExp, Boolean, parseInt, isNaN,
    require: (n) => { if (!(n in mods)) throw new Error("invalid module " + n); return mods[n]; },
    __MUSE_PHONE_TEST__: { log: (l) => logs.push(l), holdMs: opts.holdMs || 3000, wakeSteps: [50, 100, 200], wakePauseMs: 50, tickMs: 50, freezeMs: 500, kaHoldMs: opts.kaHoldMs,
      config: Object.assign({ turnTimeoutMs: 20000, linkIdleMs: 300, test: { apiBase: "http://127.0.0.1:9", noiseBase: "ws://127.0.0.1:9" } }, opts.config || {}) },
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
  return { fake, sleep, clock, toWatch, logs, send, next, fs };
}
const IDENT = { access_token: "acc-initial", refresh_token: "hatch_refresh:ref-initial", node_id: NODE_ID, access_token_saved_at: Math.floor(Date.now() / 1000) };
const RAND = Buffer.from(randomBytes(32)).toString("base64");
function voice(w, id) {
  const pcm = new Uint8Array(8000 * 2 * 2);
  for (let i = 0; i < pcm.length; i++) pcm[i] = (i * 7) & 255;
  const wav = wavFromPcm(pcm, { rate: 8000 });
  const PART = 3000, parts = Math.ceil(wav.length / PART);
  w.send({ t: "vstart", id, rate: 8000, bytes: wav.length, parts });
  for (let i = 0; i < parts; i++) w.send({ t: "vpart", id, i, b64: Buffer.from(wav.subarray(i * PART, (i + 1) * PART)).toString("base64") });
  w.send({ t: "vend", id });
}
async function paired(w) {
  await w.next("status");
  w.send({ t: "ident", id: IDENT, rand: RAND });
  await w.next("ident_ok");
}

test("asleep: the question is held, Muse wakes, the same question is answered without asking again", async () => {
  const w = phoneWorld({ asleep: true });
  await paired(w);
  voice(w, "q1");
  const e = await w.next("error", 15000, (m) => m.id === "q1");
  assert.equal(e.asleep, true); assert.equal(e.held, true);
  await wait(400);
  assert.ok(w.sleep.refused >= 2, "it looked again (" + w.sleep.refused + ")");
  w.sleep.on = false;                         // somebody spoke in the Muse app
  const a = await w.next("awake", 15000);
  assert.equal(a.id, "q1");
  const tx = await w.next("answer_text", 20000, (m) => m.id === "q1");
  assert.equal(tx.text, REPLY_TEXT);
  const s = (w.send({ t: "ping" }), await w.next("pong"));
  assert.equal(s.vm, "awake"); assert.equal(s.held, null);
});

test("asleep: a held question is dropped when Muse stays asleep, and a new question replaces it", async () => {
  const w = phoneWorld({ asleep: true, holdMs: 600 });
  await paired(w);
  voice(w, "q1");
  await w.next("error", 15000, (m) => m.id === "q1" && m.held);
  const d = await w.next("held_drop", 5000);
  assert.equal(d.id, "q1");
  voice(w, "q2");
  await w.next("error", 15000, (m) => m.id === "q2" && m.held);
  voice(w, "q3");
  const d2 = await w.next("held_drop", 5000, (m) => m.id === "q2");
  assert.equal(d2.id, "q2");
});

test("asleep at app open: hello finds it, the status says vm asleep, awake comes by itself", async () => {
  const w = phoneWorld({ asleep: true });
  await paired(w);
  w.send({ t: "hello", v: "test", rand: RAND });
  await w.next("status");
  await wait(300);
  w.send({ t: "ping" });
  const p = await w.next("pong");
  assert.equal(p.vm, "asleep");
  w.sleep.on = false;
  const a = await w.next("awake", 15000);
  assert.equal(a.id, null);
});

test("nudges are counted, and a frozen script is noticed (clock jumps 3 s between ticks)", async () => {
  const w = phoneWorld();
  await paired(w);
  for (let i = 0; i < 3; i++) w.send({ t: "nudge" });
  w.clock.off += 3000;
  await wait(200);
  w.send({ t: "ping" });
  const p = await w.next("pong");
  assert.equal(p.frozen, 1);
  assert.ok(p.frozenMaxS >= 2);
  assert.ok(w.logs.some((l) => /frozen \d+ s from .*nudges so far 3/.test(l)), w.logs.join("\n"));
});

// ---- 9.1.25: keep awake around app use, and /vm/wake (a private note)
const KA_CFG = { keepaliveMs: 100, idleCloseMs: 200, rxCheckMs: 100000, rxDeadMs: 200000 };
const until = async (pred, ms, what, w) => {
  const t0 = Date.now();
  while (!pred()) { if (Date.now() - t0 > ms) throw new Error("timed out: " + what + "\n" + w.logs.join("\n")); await wait(10); }
};

test("keepawake: hello turns it on, keepalives go while shown, hidden holds, then it goes off and the session is closed", async () => {
  const w = phoneWorld({ config: KA_CFG, kaHoldMs: 600 });
  await paired(w);
  w.send({ t: "hello", v: "test", rand: RAND });
  await w.next("status");
  await until(() => w.logs.some((l) => /keepawake: on \(the app opened\)/.test(l)), 3000, "keepawake on", w);
  await until(() => w.fake.log.keepalives.length >= 2, 3000, "keepalives", w);
  for (const k of w.fake.log.keepalives) { assert.equal(k.service, 6); assert.equal(k.end_body, false); }
  for (let i = 0; i < 4; i++) { w.send({ t: "nudge", shown: 1 }); await wait(150); }   // the watch app is shown
  w.send({ t: "ping" });
  const p = await w.next("pong");
  assert.equal(p.ka, 1); assert.equal(p.session, true);
  w.send({ t: "hidden", holdS: 0.3 });                      // the watch says 600; seconds are cut short here
  assert.ok(w.logs.some((l) => /keepawake: the app was hidden; holding up to \d+ s \(best effort/.test(l)), w.logs.join("\n"));
  await until(() => w.logs.some((l) => /keepawake: off \(the hold after the app was hidden ended/.test(l)), 4000, "keepawake off", w);
  await until(() => w.logs.some((l) => /keepawake: no task for 0 s: closing the session|keepawake: session closed \(idle\)/.test(l)), 4000, "closed", w);
  w.send({ t: "ping" });
  const p2 = await w.next("pong");
  assert.equal(p2.ka, 0); assert.equal(p2.session, false);
  const n = w.fake.log.keepalives.length;
  await wait(400);
  assert.equal(w.fake.log.keepalives.length, n, "no keepalive after the hold");
  assert.equal(w.fake.log.requests.filter((r) => r.path === "/api/gadget/control").length, w.fake.log.handshakes, "keepalives never open a new control POST");
});

test("keepawake: a nudge without shown does not hold; shown again reopens a closed session", async () => {
  const w = phoneWorld({ config: KA_CFG, kaHoldMs: 300 });
  await paired(w);
  w.send({ t: "hello", v: "test", rand: RAND });
  await w.next("status");
  await until(() => w.logs.some((l) => /keepawake: off/.test(l)), 4000, "off", w);
  await until(() => w.logs.some((l) => /closing the session/.test(l)), 4000, "closed", w);
  const hs = w.fake.log.handshakes;
  for (let i = 0; i < 3; i++) { w.send({ t: "nudge" }); await wait(60); }
  w.send({ t: "ping" });
  assert.equal((await w.next("pong")).ka, 0, "a plain nudge holds nothing");
  w.send({ t: "shown" });
  await until(() => w.fake.log.handshakes > hs, 4000, "the session opened again", w);
  assert.ok(w.logs.some((l) => /keepawake: on \(the app is shown\)/.test(l)), w.logs.join("\n"));
});

test("vm wake: Muse asleep -> one POST /vm/wake (403 today), logged by status only; the waits survive a restart", async () => {
  const w = phoneWorld({ asleep: true });
  await paired(w);
  w.send({ t: "hello", v: "test", rand: RAND });
  await w.next("status");
  await until(() => w.logs.some((l) => /vm wake: 403/.test(l)), 4000, "vm wake logged", w);
  await wait(500);                                         // several looks; the 30 s floor holds the next wake
  assert.ok(w.sleep.refused >= 2);
  assert.equal(w.fake.log.wake.length, 1);
  assert.equal(w.fake.log.wake[0].auth_ok, true);
  w.send({ t: "ping" });
  const p = await w.next("pong");
  assert.equal(p.vm, "asleep"); assert.equal(p.wake, 403);
  for (const l of w.logs) for (const secret of ["acc-initial", "ref-initial", "vmtok-synthetic", "vm-test-1"]) assert.ok(!l.includes(secret), "leaked in: " + l);
  assert.ok([...w.fs.keys()].some((k) => /muse_wake_hold/.test(k)), "the waits are in a file");
  // the phone script starts again (WearPro restarted it): the 10 min wait still holds
  const w2 = phoneWorld({ asleep: true, files: w.fs });
  w2.fake.state.access_token = w.fake.state.access_token;
  await w2.next("status");
  w2.send({ t: "hello", v: "test", rand: RAND });
  await w2.next("status");
  await wait(600);
  assert.ok(w2.logs.some((l) => /vm wake: earlier waits loaded/.test(l)), w2.logs.join("\n"));
  assert.equal(w2.fake.log.wake.length, 0, "no wake inside the saved wait");
  w.sleep.on = false; w2.sleep.on = false;
});

test("keepawake: a session that dies while the app is shown is opened again (backoff), not after it is hidden", async () => {
  const w = phoneWorld({ config: KA_CFG, kaHoldMs: 5000 });
  await paired(w);
  w.send({ t: "hello", v: "test", rand: RAND });
  await w.next("status");
  await until(() => w.fake.log.keepalives.length >= 1, 3000, "keepalive", w);
  const hs = w.fake.log.handshakes;
  w.fake.conns[w.fake.conns.length - 1].closeClient();      // the server drops the socket
  await until(() => w.fake.log.handshakes > hs, 8000, "reopened while shown", w);
  // 9.1.25 review 2: the handshake comes before link.register and the "open" line; wait for the line
  // (under a loaded machine the check right after the handshake failed about 1 run in 8)
  await until(() => w.logs.some((l) => /Muse session open \(keepawake: the app is shown/.test(l)), 8000, "the open line", w);
  w.send({ t: "hidden", holdS: 5 });
  await wait(100);
  const hs2 = w.fake.log.handshakes;
  w.fake.conns[w.fake.conns.length - 1].closeClient();
  await wait(1500);
  assert.equal(w.fake.log.handshakes, hs2, "no reopen after the app was hidden");
});

// 9.1.25 review: the watch's holdS bounds the hold; the wake's answer comes before the next look
test("keepawake: holdS from the watch bounds the hold (0 holds nothing); a watch without holdS gets kaHoldMs", async () => {
  const w = phoneWorld({ config: KA_CFG, kaHoldMs: 5000 });
  await paired(w);
  w.send({ t: "hello", v: "test", rand: RAND, holdS: 0.3 });
  await w.next("status");
  await until(() => w.logs.some((l) => /keepawake: off/.test(l)), 4000, "off after holdS", w);
  for (let i = 0; i < 3; i++) { w.send({ t: "nudge", shown: 1, holdS: 0 }); await wait(60); }
  w.send({ t: "ping" });
  assert.equal((await w.next("pong")).ka, 0, "shown:1 with holdS 0 holds nothing");
  w.send({ t: "nudge", shown: 1 });                         // an older watch: no holdS
  await wait(100);
  w.send({ t: "ping" });
  assert.equal((await w.next("pong")).ka, 1);
});

test("vm wake: a look waits for the wake's answer; after a 2xx Muse is found awake", async () => {
  const w = phoneWorld({ asleep: true });
  w.fake.state.wakeStatus = 200;
  await paired(w);
  w.send({ t: "hello", v: "test", rand: RAND });
  await w.next("status");
  await until(() => w.fake.log.wake.length >= 1, 4000, "wake sent", w);
  w.sleep.on = false;                                       // the wake worked
  await w.next("awake", 8000);
  assert.ok(w.logs.some((l) => /vm wake: 200/.test(l)), w.logs.join("\n"));
  w.send({ t: "ping" });
  assert.equal((await w.next("pong")).vm, "awake");
});

// 9.1.25 review 2: one wake writes the waits twice (floor, then the answer); a slow first write must not
// leave the older record in the file (a restart would then wait only the 30 s floor, not the 10 min)
test("vm wake: the waits file ends with the newest record even when the first write lands last", async () => {
  const w = phoneWorld({ asleep: true, writeDelay: (uri, n) => (/muse_wake_hold/.test(uri) && n === 1 ? 120 : 0) });
  await paired(w);
  w.send({ t: "hello", v: "test", rand: RAND });
  await w.next("status");
  await until(() => w.logs.some((l) => /vm wake: 403/.test(l)), 4000, "vm wake logged", w);
  await wait(400);
  const key = [...w.fs.keys()].find((k) => /muse_wake_hold/.test(k));
  assert.ok(key, "the waits are in a file");
  const rec = JSON.parse(Buffer.from(w.fs.get(key)).toString("utf8"));
  assert.equal(Object.keys(rec.vms || {}).length, 1, "the 10 min wait of the VM is in the file: " + JSON.stringify(Object.keys(rec)));
  const e = Object.values(rec.vms)[0];
  assert.ok(e.until - Date.now() > 500000, "about 10 min left");
  w.sleep.on = false;
});

// 9.1.26: the watch's sound is chosen as 0 -> the text only, no TTS asked
test("quiet: a vend with quiet gets the text and an answer without audio; no TTS request, no pieces", async () => {
  const w = phoneWorld();
  await paired(w);
  const pcm = new Uint8Array(8000 * 2 * 2);
  for (let i = 0; i < pcm.length; i++) pcm[i] = (i * 7) & 255;
  const wav = wavFromPcm(pcm, { rate: 8000 });
  const PART = 3000, parts = Math.ceil(wav.length / PART);
  w.send({ t: "vstart", id: "q1", rate: 8000, bytes: wav.length, parts });
  for (let i = 0; i < parts; i++) w.send({ t: "vpart", id: "q1", i, b64: Buffer.from(wav.subarray(i * PART, (i + 1) * PART)).toString("base64") });
  w.send({ t: "vend", id: "q1", quiet: true });
  const tx = await w.next("answer_text", 20000, (m) => m.id === "q1");
  assert.equal(tx.text, REPLY_TEXT);
  const an = await w.next("answer", 20000, (m) => m.id === "q1");
  assert.equal(an.audio, false);
  await wait(200);
  assert.equal(w.fake.log.tts.length, 0, "no TTS request");
  assert.equal(w.toWatch.filter((m) => m.t === "audio_part").length, 0, "no pieces");
  assert.ok(w.logs.some((l) => /quiet q1/.test(l)));
  // the next question with sound gets its voice again
  voice(w, "q2");
  const an2 = await w.next("answer", 20000, (m) => m.id === "q2");
  assert.equal(an2.audio, true);
  assert.ok(w.fake.log.tts.length >= 1);
});
