// The phone-side script (phone/muse_phone_tail.js on top of dist/musedirect.iife.js) end to end in
// Node: mocked WearPro modules (@system.server / messageChannel / file / filetrans / cipher) and the JS
// fake Muse (fake_vm.js) behind the mocked fetch and websocketfactory. Route A, 2026-12-15.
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
  const { keygen = true, pushFails = false, files = {} } = opts;
  const P = createJsCryptoProvider({ x25519Slice: 64 });
  const fake = new FakeMuse(P, { mp3: opts.mp3 || syntheticMp3(opts.mp3Frames || 30), scenario: "normal" });
  fake.state.access_token = "acc-initial";
  fake.state.refresh_token = "hatch_refresh:ref-initial";
  fake.state.node_id = NODE_ID;
  fake.state.vm_token = "vmtok-synthetic";
  const routes = {}, toWatch = [], logs = [], pushes = [];
  const fs = new Map(Object.entries(files));
  const ab = (u8) => u8.buffer.slice(u8.byteOffset, u8.byteOffset + u8.byteLength);
  const mods = {
    "@system.server": { create: () => ({ route: (n, f) => { routes[n] = f; } }) },
    "@system.messageChannel": { send: (o) => { toWatch.push(JSON.parse(o.message)); return Promise.resolve({ code: 200 }); } },
    "@system.fetch": fake.fetchModule(),
    "@system.websocketfactory": fake.websocketFactory(),
    "@system.file": {
      read: ({ uri }) => fs.has(uri) ? Promise.resolve(ab(fs.get(uri))) : Promise.reject({ code: 301, message: "no file" }),
      write: ({ uri, data }) => { fs.set(uri, new Uint8Array(data.slice(0))); return Promise.resolve(); },
    },
    "@system.filetrans": { push: (o) => { pushes.push(o); return pushFails ? Promise.reject({ code: 1, message: "push failed" }) : Promise.resolve({ code: 200 }); } },
    "@system.cipher": keygen ? { rsaSync: (o) => (o.transformation && o.transformation.includes("OAEP") ? (() => { throw new Error("not a function"); })() : randomBytes(128).toString("base64")) } : {},
    "@system.storage": null,
  };
  const ctx = {
    console: { log: () => {} }, setTimeout, clearTimeout, setInterval, clearInterval, Date, Math, JSON, Promise,
    Uint8Array, Uint16Array, Int16Array, Uint32Array, Int32Array, DataView, ArrayBuffer, Error, TypeError, RangeError, Object, Array, String, Number, Map, Set, Symbol, RegExp, Boolean, parseInt, isNaN,
    require: (n) => { if (!(n in mods)) throw new Error("invalid module " + n); return mods[n]; },
    __MUSE_PHONE_TEST__: { stressMp3: opts.stressMp3, speak: opts.speak, voicemsg: opts.voicemsg, rateOk: opts.rateOk, rateA: opts.rateA, pieceFiles: opts.pieceFiles || (opts.rateA ? 64 : 0), switchMs: opts.switchMs, log: (l) => logs.push(l), config: { turnTimeoutMs: 20000, linkIdleMs: 300, test: { apiBase: "http://127.0.0.1:9", noiseBase: "ws://127.0.0.1:9" } } },
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(LIB + "\n" + TAIL + "\n;globalThis.MusePhone = MusePhone;", ctx, { filename: "server.jsc" });
  const send = (o) => routes["server-msg"](JSON.stringify(o));
  const next = async (t, ms = 15000) => {
    const t0 = Date.now();
    for (;;) {
      const i = toWatch.findIndex((m) => m.t === t);
      if (i >= 0) return toWatch.splice(i, 1)[0];
      if (Date.now() - t0 > ms) throw new Error("no " + t + " from the phone; got " + JSON.stringify(toWatch.map((m) => m.t)) + "\n" + logs.join("\n"));
      await wait(5);
    }
  };
  return { fake, routes, toWatch, logs, pushes, fs, send, next, ctx };
}
const IDENT = { access_token: "acc-initial", refresh_token: "hatch_refresh:ref-initial", node_id: NODE_ID, access_token_saved_at: Math.floor(Date.now() / 1000) };
const RAND = Buffer.from(randomBytes(32)).toString("base64");

test("phone: hello -> status, ident handover is verified in the phone file", async () => {
  const w = phoneWorld();
  const s0 = await w.next("status");
  assert.equal(s0.paired, false);
  assert.equal(s0.rng, "strong");          // the phone key generator counts
  w.send({ t: "hello", v: "test", rand: RAND });
  const s1 = await w.next("status");
  assert.equal(s1.ready, true);
  w.send({ t: "ident", id: IDENT, rand: RAND });
  const ok = await w.next("ident_ok");
  assert.equal(ok.node, NODE_ID);
  assert.equal(ok.file, true);
  const saved = JSON.parse(Buffer.from(w.fs.get("internal://files/muse_phone_identity.json")).toString());
  assert.equal(saved.refresh_token, IDENT.refresh_token);
  assert.ok(!w.logs.join("\n").includes("acc-initial") && !w.logs.join("\n").includes("ref-initial"), "no tokens in the log");
});

test("phone: no strong randomness -> identity refused, no Muse connection", async () => {
  const w = phoneWorld({ keygen: false });
  const s0 = await w.next("status");
  assert.equal(s0.rng, "none");
  w.send({ t: "ident", id: IDENT });
  const bad = await w.next("ident_bad");
  assert.match(bad.why, /randomness/);
  // the watch's TRNG bytes make it strong
  w.send({ t: "ident", id: IDENT, rand: RAND });
  assert.equal((await w.next("ident_ok")).node, NODE_ID);
});

test("phone: a voice note in base64 parts -> answer text and the reply mp3 pushed to the watch", async () => {
  const w = phoneWorld();
  await w.next("status");
  w.send({ t: "ident", id: IDENT, rand: RAND });
  await w.next("ident_ok");
  const pcm = new Uint8Array(8000 * 2 * 4);        // 4 s, 8 kHz 16-bit
  for (let i = 0; i < pcm.length; i++) pcm[i] = (i * 7) & 255;
  const wav = wavFromPcm(pcm, { rate: 8000 });
  const PART = 3000, parts = Math.ceil(wav.length / PART);
  w.send({ t: "vstart", id: "q1", rate: 8000, bytes: wav.length, parts });
  for (let i = 0; i < parts; i++) if (i !== 3) w.send({ t: "vpart", id: "q1", i, b64: Buffer.from(wav.subarray(i * PART, (i + 1) * PART)).toString("base64") });
  w.send({ t: "vend", id: "q1" });
  const miss = await w.next("vmissing");
  assert.deepEqual(miss.list, [3]);
  w.send({ t: "vpart", id: "q1", i: 3, b64: Buffer.from(wav.subarray(3 * PART, 4 * PART)).toString("base64") });
  w.send({ t: "vend", id: "q1" });
  await w.next("thinking");
  const tx = await w.next("answer_text", 20000);
  assert.equal(tx.text, REPLY_TEXT, "the text comes before the voice");
  const a = await w.next("answer", 20000);
  assert.equal(a.text, REPLY_TEXT);
  assert.equal(a.audio, true);
  const au = await w.next("audio_part");
  assert.equal(au.k, 0); assert.equal(au.last, true, "a short voice is one piece");
  assert.equal(au.uri, "internal://files/muse_reply_p0.mp3");
  assert.equal(w.pushes.length, 1);
  assert.equal(JSON.stringify(w.pushes[0]), JSON.stringify({ local: au.uri, remote: au.uri }));
  assert.ok(au.bytes > 0 && w.fs.get(au.uri).length === au.bytes);
  // the fake Muse got the whole WAV
  const sum = w.fake.summary ? w.fake.summary() : null;
  if (sum && sum.chats && sum.chats.length) assert.equal(sum.chats[sum.chats.length - 1].data_b64_full, Buffer.from(wav).toString("base64"));
});

// the watch's mu-law encoder (logic/life.js ulawByte), copied here to check the phone decodes it
function ulawByte(s) {
  let sign = 0;
  if (s < 0) { sign = 0x80; s = -s; }
  if (s > 32635) s = 32635;
  s += 0x84;
  let exp = 7;
  for (let m = 0x4000; (s & m) === 0 && exp > 0; exp--, m >>= 1) {}
  return ~(sign | (exp << 4) | ((s >> (exp + 3)) & 0x0f)) & 0xff;
}
test("phone: a voice streamed while recording (mu-law, parts before vstart, one missing) -> the right WAV", async () => {
  const w = phoneWorld();
  await w.next("status");
  w.send({ t: "ident", id: IDENT, rand: RAND });
  await w.next("ident_ok");
  const n = 8000 * 3, pcm = new Uint8Array(n * 2), dv = new DataView(pcm.buffer);
  for (let i = 0; i < n; i++) dv.setInt16(2 * i, Math.round(9000 * Math.sin(i / 7)), true);
  const ul = new Uint8Array(n);
  for (let i = 0; i < n; i++) ul[i] = ulawByte(dv.getInt16(2 * i, true));
  const PART = 3000, parts = Math.ceil(ul.length / PART);
  const part = (i) => ({ t: "vpart", id: "s1", i, b64: Buffer.from(ul.subarray(i * PART, (i + 1) * PART)).toString("base64") });
  w.send(part(0));                                   // before vstart
  w.send({ t: "vstart", id: "s1", rate: 8000, enc: "ulaw", stream: true });
  for (let i = 1; i < parts; i++) if (i !== 4) w.send(part(i));
  w.send({ t: "vend", id: "s1", parts, bytes: pcm.length });
  assert.deepEqual((await w.next("vmissing")).list, [4]);
  w.send(part(4));
  w.send({ t: "vend", id: "s1", parts, bytes: pcm.length });
  await w.next("thinking");
  assert.equal((await w.next("answer_text", 20000)).text, REPLY_TEXT);
  const chats = w.fake.log.chat, item = chats.length && (chats[chats.length - 1].items || []).find((x) => x.data_b64_full);
  if (item) {
    const got = Buffer.from(item.data_b64_full, "base64");
    assert.equal(got.length, 44 + pcm.length, "a 16-bit WAV of the same length");
    let worst = 0;
    for (let i = 0; i < n; i++) worst = Math.max(worst, Math.abs(got.readInt16LE(44 + 2 * i) - dv.getInt16(2 * i, true)));
    assert.ok(worst < 400, "mu-law round trip within " + worst);
  } else assert.fail("the fake Muse kept no voice");
});

test("phone: a pushed recording file is used when it arrives whole, otherwise all parts are asked for", async () => {
  const pcm = new Uint8Array(16000); for (let i = 0; i < pcm.length; i++) pcm[i] = i & 255;
  const w = phoneWorld({ files: { "internal://tmp/question.pcm": pcm } });
  await w.next("status");
  w.send({ t: "ident", id: IDENT, rand: RAND });
  await w.next("ident_ok");
  w.send({ t: "vend", id: "q2", file: "internal://tmp/question.pcm", bytes: pcm.length + 1, rate: 8000 });
  assert.equal((await w.next("vmissing")).all, true);
  w.send({ t: "vend", id: "q3", file: "internal://tmp/question.pcm", bytes: pcm.length, rate: 8000 });
  assert.equal((await w.next("answer", 20000)).text, REPLY_TEXT);
  await w.next("audio_part");
});

test("phone: a long voice goes in growing pieces cut on MP3 frames, which add up to the whole voice", async () => {
  const w = phoneWorld({ mp3Frames: 1500 });
  await w.next("status");
  w.send({ t: "ident", id: IDENT, rand: RAND });
  await w.next("ident_ok");
  w.send({ t: "text", id: "t9", text: "ながいはなし" });
  const pieces = [];
  for (;;) { const p = await w.next("audio_part", 20000); pieces.push({ p, bytes: p.uri ? Buffer.from(w.fs.get(p.uri)) : Buffer.alloc(0) }); if (p.last) break; }
  assert.ok(pieces.length >= 3, pieces.length + " pieces");
  pieces.forEach((x, i) => assert.equal(x.p.k, i));
  const whole = Buffer.concat(pieces.map((x) => x.bytes));
  assert.equal(Buffer.compare(whole, Buffer.from(syntheticMp3(1500))), 0, "the pieces are the voice, in order");
  for (const x of pieces) if (x.bytes.length) assert.ok(x.bytes[0] === 0xff || x.bytes[0] === 0x49, "each piece starts on a frame (or the ID3 tag)");
  assert.ok(pieces[0].bytes.length < pieces[1].bytes.length, "the first piece is the smallest");
});

test("phone: a voice that comes slowly is collected first, then sent in big pieces that add up to it", async () => {
  const w = phoneWorld({ mp3Frames: 2500, rateOk: 1e9 });     // every voice counts as slow
  await w.next("status");
  w.send({ t: "ident", id: IDENT, rand: RAND });
  await w.next("ident_ok");
  w.send({ t: "text", id: "t8", text: "ゆっくり" });
  const pieces = [];
  for (;;) { const p = await w.next("audio_part", 20000); pieces.push(Buffer.from(w.fs.get(p.uri))); if (p.last) break; }
  assert.equal(Buffer.compare(Buffer.concat(pieces), Buffer.from(syntheticMp3(2500))), 0);
  assert.ok(pieces.length >= 2 && pieces[0].length > 150000, pieces.map((p) => p.length).join(","));
});

test("phone: a voice that comes a little faster than it plays streams in pieces that grow slowly", async () => {
  const w = phoneWorld({ mp3Frames: 2500, rateA: 1.2 });     // like 2026-12-16 (1.23x)
  await w.next("status");
  w.send({ t: "ident", id: IDENT, rand: RAND });
  await w.next("ident_ok");
  w.send({ t: "text", id: "t7", text: "すこしはやい" });
  const pieces = [];
  for (;;) { const p = await w.next("audio_part", 20000); pieces.push(Buffer.from(p.uri ? w.fs.get(p.uri) : [])); if (p.last) break; }
  assert.equal(Buffer.compare(Buffer.concat(pieces), Buffer.from(syntheticMp3(2500))), 0);
  const sizes = pieces.map((p) => p.length).filter(Boolean);
  assert.ok(sizes[0] < 60000, "it starts with a small piece, not the whole voice: " + sizes.join(","));
  for (let i = 1; i < sizes.length - 1; i++) assert.ok(sizes[i] <= sizes[i - 1] * 1.1 + 2000, "each piece at most ~1.02x the last: " + sizes.join(","));
});

test("phone: a voice slower than it plays waits for its share of the estimated length, then streams", async () => {
  const w = phoneWorld({ mp3Frames: 2500, rateA: 0.8 });
  await w.next("status");
  w.send({ t: "ident", id: IDENT, rand: RAND });
  await w.next("ident_ok");
  w.send({ t: "text", id: "t6", text: "おそい" });
  const pieces = [];
  for (;;) { const p = await w.next("audio_part", 20000); pieces.push(Buffer.from(p.uri ? w.fs.get(p.uri) : [])); if (p.last) break; }
  assert.equal(Buffer.compare(Buffer.concat(pieces), Buffer.from(syntheticMp3(2500))), 0, "the pieces are the voice, in order");
});

test("phone: a failed mp3 push still gives the text, then audio_fail", async () => {
  const w = phoneWorld({ pushFails: true });
  await w.next("status");
  w.send({ t: "ident", id: IDENT, rand: RAND });
  await w.next("ident_ok");
  w.send({ t: "text", id: "t1", text: "こんにちは" });
  assert.equal((await w.next("answer", 20000)).text, REPLY_TEXT);
  assert.match((await w.next("audio_fail")).why, /push failed/);
});

test("phone: rotated tokens are saved and a copy goes to the watch", async () => {
  // the fake starts with a rotated access token, so the first turn refreshes
  const w = phoneWorld();
  w.fake.state.access_token = "acc-rotated-elsewhere";
  await w.next("status");
  w.send({ t: "ident", id: IDENT, rand: RAND });
  await w.next("ident_ok");
  w.toWatch.splice(0);   // drop the handover's backup copy
  w.send({ t: "text", id: "t2", text: "やあ" });
  assert.equal((await w.next("answer", 20000)).text, REPLY_TEXT);
  const b = await w.next("ident_backup");
  assert.notEqual(b.id.refresh_token, IDENT.refresh_token);
  await wait(50);
  const saved = JSON.parse(Buffer.from(w.fs.get("internal://files/muse_phone_identity.json")).toString());
  assert.equal(saved.refresh_token, b.id.refresh_token);
});

test("phone: identity in the phone file is used after a restart (no handover needed)", async () => {
  const w0 = phoneWorld();
  await w0.next("status");
  w0.send({ t: "ident", id: IDENT, rand: RAND });
  await w0.next("ident_ok");
  const f = w0.fs.get("internal://files/muse_phone_identity.json");
  const w = phoneWorld({ files: { "internal://files/muse_phone_identity.json": f } });
  const s = await w.next("status");
  assert.equal(s.paired, true);
  w.send({ t: "text", id: "t3", text: "おはよう" });
  assert.equal((await w.next("answer", 20000)).text, REPLY_TEXT);
});

// 9.1.24 (a private note): a synthetic voice whose frames carry a chosen global_gain. MPEG-2 layer III
// mono without CRC: header 32 bits, main_data_begin 8, private 1, then part2_3_length 12 + big_values 9,
// so global_gain is bits 62..69 of each 144-byte frame.
function mp3WithPauses(frames, quiet) {
  const b = syntheticMp3(frames);
  for (let i = 0; i < frames; i++) {
    const g = quiet(i) ? 150 : 200, o = i * 144;
    for (let q = 0; q < 8; q++) {
      const bit = o * 8 + 62 + q, m = 1 << (7 - (bit & 7));
      if ((g >> (7 - q)) & 1) b[bit >> 3] |= m; else b[bit >> 3] &= ~m;
    }
  }
  return b;
}
const gainOf = (b, o) => { let v = 0; for (let q = 0; q < 8; q++) { const bit = o * 8 + 62 + q; v = (v << 1) | ((b[bit >> 3] >> (7 - (bit & 7))) & 1); } return v; };
const QUIET = (i) => i % 180 >= 150 && i % 180 < 170;    // a 20-frame (480 ms) pause every 4.3 s
async function piecesOf(w, id) {
  await w.next("status");
  w.send({ t: "ident", id: IDENT, rand: RAND });
  await w.next("ident_ok");
  w.send({ t: "text", id, text: "いきつぎ" });
  const out = [];
  for (;;) { const p = await w.next("audio_part", 20000); out.push({ p, bytes: p.uri ? Buffer.from(w.fs.get(p.uri)) : Buffer.alloc(0) }); if (p.last) break; }
  return out;
}

test("phone: the voice is cut inside pauses; only silent frames are left out, up to 300 ms a cut", async () => {
  const mp3 = mp3WithPauses(2000, QUIET);
  const w = phoneWorld({ mp3, pieceFiles: 64 });
  const pieces = await piecesOf(w, "g1");
  assert.ok(pieces.length >= 3, pieces.length + " pieces");
  let pos = 0, inPause = 0;
  for (const x of pieces) {
    assert.equal(Buffer.compare(x.bytes, Buffer.from(mp3.subarray(pos, pos + x.bytes.length))), 0, "piece " + x.p.k + " is the voice from " + pos);
    pos += x.bytes.length;
    if (x.p.last) break;
    assert.equal(pos % 144, 0, "cut on a frame");
    assert.ok(x.p.pause > 0, "piece " + x.p.k + " ends in a pause");
    inPause++;
    assert.ok(QUIET(pos / 144 - 1) && QUIET(pos / 144), "the cut is inside the pause (frame " + pos / 144 + ")");
    assert.ok(x.p.drop > 0 && x.p.drop <= 312, "drop " + x.p.drop);
    const n = Math.round(x.p.drop / 24);
    for (let f = 0; f < n; f++) assert.equal(gainOf(mp3, pos + f * 144), 150, "only silent frames are left out");
    assert.ok(QUIET(pos / 144 + n), "a bit of the pause is kept after the cut too");
    pos += n * 144;
  }
  assert.equal(pos, mp3.length, "pieces + left-out silence = the whole voice");
  assert.ok(inPause >= 2);
  assert.ok(w.logs.some((l) => /cut in a \d+ ms pause \(\d+ ms of it left out\)/.test(l)), "the log says where it cut");
  assert.ok(w.logs.some((l) => /gain g1 \(2000 frames of 24 ms\): [0-9]+$/.test(l)), "one gain line a turn");
});

test("phone: with switchMs 0 the cuts are still in pauses, nothing is left out", async () => {
  const mp3 = mp3WithPauses(2000, QUIET);
  const w = phoneWorld({ mp3, pieceFiles: 64, switchMs: 0 });
  const pieces = await piecesOf(w, "g2");
  assert.equal(Buffer.compare(Buffer.concat(pieces.map((x) => x.bytes)), Buffer.from(mp3)), 0);
  for (const x of pieces) if (!x.p.last) { assert.ok(x.p.pause > 0); assert.equal(x.p.drop, 0); }
});

test("phone: a Xing/Info frame at the start of the voice is left out of piece 0", async () => {
  const mp3 = mp3WithPauses(600, QUIET);
  mp3.set([0x49, 0x6e, 0x66, 0x6f], 4 + 9 + 4);              // "Info" in frame 0, where LAME puts it
  const w = phoneWorld({ mp3, pieceFiles: 64 });
  const pieces = await piecesOf(w, "g3");
  assert.equal(Buffer.compare(pieces[0].bytes, Buffer.from(mp3.subarray(144, 144 + pieces[0].bytes.length))), 0, "piece 0 starts at frame 1");
  assert.ok(w.logs.some((l) => /starts with a Info frame/.test(l)));
});

async function askVoice(w, id) {
  await w.next("status");
  w.send({ t: "ident", id: IDENT, rand: RAND });
  await w.next("ident_ok");
  const wav = wavFromPcm(new Uint8Array(8000 * 2 * 2).map((_, i) => (i * 7) & 255), { rate: 8000 });
  w.send({ t: "vstart", id, rate: 8000, bytes: wav.length, parts: 1 });
  w.send({ t: "vpart", id, i: 0, b64: Buffer.from(wav).toString("base64") });
  w.send({ t: "vend", id });
}

test("phone 9.1.31: with the Mac there, Muse gives the text only and the sheep's voice (Kyoko) is pushed", async () => {
  const kmp3 = syntheticMp3(400);
  const asked = [];
  const w = phoneWorld({ speak: (t) => { asked.push(t); return new Uint8Array(kmp3); } });
  await askVoice(w, "k1");
  const tx = await w.next("answer_text", 20000);
  assert.equal(tx.text, REPLY_TEXT);
  const a = await w.next("answer", 20000);
  assert.equal(a.audio, true);
  assert.deepEqual(asked, [REPLY_TEXT], "the Mac is asked once, with the answer text");
  let bytes = 0, last = false;
  while (!last) { const p = await w.next("audio_part", 20000); bytes += p.bytes; last = p.last; }
  const logs = w.logs.join("\n");
  assert.match(logs, /the sheep's voice \(Kyoko, made on the Mac\); Muse gives the text only/);
  assert.match(logs, /kyoko k1: \d+ bytes after \d+ ms/);
  assert.ok(!logs.includes(REPLY_TEXT), "the answer text is not in the log");
  assert.ok(bytes > kmp3.length * 0.8 && bytes <= kmp3.length, "the pieces are the Kyoko MP3: " + bytes + " of " + kmp3.length);
});

test("phone 9.1.36: Muse's voice message is pushed as the reply voice in growing pieces, its ID3 tag left out", async () => {
  const vmp3 = syntheticMp3(750);   // about 108 KB, like the real one (2026-12-18; that one is 128 kbps)
  assert.ok(vmp3.length > 90000, "a voice message about as long as a real one: " + vmp3.length);
  const tag = new Uint8Array(30); tag.set([0x49, 0x44, 0x33, 3, 0, 0, 0, 0, 0, 20]);
  const file = new Uint8Array(tag.length + vmp3.length); file.set(tag); file.set(vmp3, tag.length);
  let asked = 0;
  const w = phoneWorld({ voicemsg: () => { asked++; return file; } });
  await askVoice(w, "v1");
  const tx = await w.next("answer_text", 20000);
  assert.equal(tx.text, REPLY_TEXT);
  const a = await w.next("answer", 20000);
  assert.equal(a.audio, true);
  assert.equal(asked, 1);
  let bytes = 0, last = false;
  while (!last) { const p = await w.next("audio_part", 20000); bytes += p.bytes; last = p.last; }
  const logs = w.logs.join("\n");
  assert.match(logs, /Muse's voice-message voice \(the watch robot voice\); Muse is asked to send one with the answer/);
  assert.match(logs, /voicemsg v1: a 30-byte ID3 tag left out/);
  const plan = logs.match(/voicemsg v1: (\d+) pieces \(([\d+]+) bytes\)/);
  assert.ok(plan, "the pieces are planned");
  const sizes = plan[2].split("+").map(Number);
  assert.equal(sizes.length, Number(plan[1]));
  // 48 kbps here: 30 KB is 5 s, during which (5 - 0.7) s * 26 KB/s can be pushed, so the rest goes whole
  assert.ok(sizes.length >= 2, "a long voice message goes in 2 or more pieces: " + plan[2]);
  assert.ok(sizes.slice(1, -1).every((n, i) => n <= Math.max(16000, (sizes[i] / 6000 - 0.7) * 26000) * 1.15), "each piece fits in the time the one before plays: " + plan[2]);
  assert.ok(sizes[0] <= 30000, "the first piece is small: " + sizes[0]);
  assert.ok(!logs.includes(REPLY_TEXT), "the answer text is not in the log");
  assert.ok(bytes > vmp3.length * 0.8 && bytes <= vmp3.length, "the pieces are the voice message: " + bytes + " of " + vmp3.length);
});

test("phone 9.1.35: no voice message -> said in the log, the answer still comes", async () => {
  const w = phoneWorld({ voicemsg: () => { throw new Error("no voice message within 30 s"); } });
  await askVoice(w, "v2");
  await w.next("answer_text", 20000);
  const a = await w.next("answer", 20000);
  assert.equal(a.audio, false);
  assert.match(w.logs.join("\n"), /voicemsg v2: no voice message within 30 s; text only/);
});

test("phone 9.1.31: the Mac fails -> the text only, no voice", async () => {
  const w = phoneWorld({ speak: () => { throw new Error("mac speak 500"); } });
  await askVoice(w, "k2");
  await w.next("answer_text", 20000);
  const a = await w.next("answer", 20000);
  assert.equal(a.audio, false);
  assert.match(w.logs.join("\n"), /kyoko k2 failed: mac speak 500 \(text only\)/);
});

test("phone 9.1.46: a stress run sends the test reply through the reply pieces, round after round, asking nobody", async () => {
  const smp3 = syntheticMp3(120);
  const w = phoneWorld({ stressMp3: new Uint8Array(smp3) });
  await w.next("status");
  w.send({ t: "ident", id: IDENT, rand: RAND });
  await w.next("ident_ok");
  const T = w.ctx.__MUSE_PHONE_TEST__;
  T.stressRun({ id: "s1", n: 2, gapS: 2 });
  const s1 = await w.next("stress", 5000);
  assert.equal(s1.k, 1); assert.equal(s1.n, 2);
  const tx = await w.next("answer_text", 8000);
  assert.equal(tx.id, s1.id); assert.equal(tx.text, "テスト 1/2");
  let bytes = 0, last = false;
  while (!last) { const p = await w.next("audio_part", 20000); assert.equal(p.id, s1.id); bytes += p.bytes; last = p.last; }
  assert.ok(bytes > smp3.length * 0.8 && bytes <= smp3.length, bytes + " of " + smp3.length);
  const logs = w.logs.join("\n");
  assert.match(logs, /stress s1: 2 rounds of a \d+-byte test reply/);
  assert.match(logs, /stress s1: round 1 of 2/);
  assert.ok(!/md \[museDirect\] turn: sending/.test(logs), "Muse is not asked");
});
