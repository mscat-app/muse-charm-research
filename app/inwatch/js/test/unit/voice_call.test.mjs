// The realtime voice call probe (src/voice_call.js, museDirect call()) against the fake Muse's /voice/realtime:
// the second voice-only Noise session (app_id=hatch-web, no link.register), the admission record and
// capability offer, 24 kHz appends paced to real time, the server events, and the end-call on every way out.
// (private_notes)
import { test } from "node:test";
import assert from "node:assert/strict";
import { memoryStorage, NODE_ID } from "../support/loopback.js";
import { FakeMuse, VM_ID, CALL_REPLY_TEXT, CALL_HEARD_TEXT, CALL_THREAD_ID } from "../support/fake_vm.js";
import { createMuseDirect } from "../../src/muse_direct.js";
import { createJsCryptoProvider } from "../../src/crypto_provider.js";
import { wavFromPcm } from "../../src/audio.js";
import { b64Decode, b64Encode } from "../../src/bytes.js";
import { parseWav, wavUpsampler, endCallConfirmed, admissionRecord, FRAME_SAMPLES } from "../../src/voice_call.js";

const TEST = { apiBase: "http://127.0.0.1:9", noiseBase: "ws://127.0.0.1:9" };
const P = createJsCryptoProvider({ x25519Slice: 64 });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const UUID4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

function world(state = {}) {
  const fake = new FakeMuse(P, {});
  Object.assign(fake.state, { access_token: "acc-initial", refresh_token: "hatch_refresh:ref-initial", node_id: NODE_ID, vm_token: "vmtok-synthetic" }, state);
  const logs = [];
  const md = createMuseDirect({
    platform: { fetch: fake.fetchModule(), storage: memoryStorage(), websocketfactory: fake.websocketFactory(), cryptoProvider: P, log: (l) => logs.push(l) },
    config: { transport: "websocketfactory", turnTimeoutMs: 10000, test: TEST },
  });
  md.setup({ access_token: "acc-initial", refresh_token: "hatch_refresh:ref-initial", node_id: NODE_ID, access_token_saved_at: Math.floor(Date.now() / 1000) });
  return { fake, md, logs };
}
// 8 kHz 16-bit mono: a tone of ms milliseconds
function question(ms, amp = 6000) {
  const n = ms * 8, pcm = new Uint8Array(n * 2);
  for (let i = 0; i < n; i++) { const v = Math.round(amp * Math.sin(i / 5) + 200); pcm[2 * i] = v & 255; pcm[2 * i + 1] = (v >> 8) & 255; }
  return wavFromPcm(pcm, { rate: 8000 });
}
function sinks() {
  const s = { events: [], samples: 0, deltas: 0, texts: [] };
  s.opts = { onEvent: (t) => s.events.push(t), onAudio: (p) => { assert.ok(p instanceof Int16Array); s.samples += p.length; s.deltas++; }, onText: (t, i) => s.texts.push(Object.assign({ t }, i)) };
  return s;
}
function noSecrets(logs, fake) {
  const all = logs.join("\n");
  for (const secret of [CALL_REPLY_TEXT, CALL_HEARD_TEXT, VM_ID, "vmtok-synthetic", "acc-initial", "ref-initial", "SECRET-SERVER-TEXT", "sess-fake-1", CALL_THREAD_ID]) assert.ok(!all.includes(secret), "the log has no " + secret);
  for (const c of fake.log.calls) assert.ok(!all.includes(c.query_call_id), "the log has no whole call id");
}

test("bytes: b64Decode is the inverse of b64Encode, and refuses what is not base64", () => {
  for (let n = 0; n < 70; n++) {
    const b = new Uint8Array(n); for (let i = 0; i < n; i++) b[i] = (i * 37 + n) & 255;
    assert.deepEqual(b64Decode(b64Encode(b)), b);
  }
  assert.equal(b64Decode("ab$="), null);
  assert.equal(b64Decode("A"), null);
});

test("call: WAV parsing, 8 -> 24 kHz linear upsampling, admission record and end-call answer rules", () => {
  const pcm = new Uint8Array(8 * 2);
  for (let i = 0; i < 8; i++) { const v = i * 300 - 900; pcm[2 * i] = v & 255; pcm[2 * i + 1] = (v >> 8) & 255; }
  const wav = wavFromPcm(pcm, { rate: 8000 });
  const src = parseWav(wav);
  assert.deepEqual(src, { rate: 8000, off: 44, n: 8 });
  const up = wavUpsampler(wav, src);
  assert.equal(up.outN, 24); assert.equal(up.frames, 1);
  const out = new Uint8Array(FRAME_SAMPLES * 2);
  assert.equal(up.frame(out), 24, "24 of the 960 samples are speech");
  const s = (i) => { const x = out[2 * i] | (out[2 * i + 1] << 8); return x & 0x8000 ? x - 0x10000 : x; };
  for (let i = 0; i < 21; i++) assert.equal(s(i), Math.round(-900 + 300 * (i / 3)), "sample " + i + " lies on the line between the 8 kHz samples");
  assert.equal(s(23), 1200); assert.equal(s(24), 0, "zeros after the speech");
  assert.throws(() => parseWav(wavFromPcm(pcm, { rate: 8000, channels: 2 })), /mono/);
  assert.throws(() => parseWav(new Uint8Array(40)), /RIFF/);
  assert.equal(JSON.stringify(admissionRecord("c-1", "gadget-a1b2c3")),
    '{"type":"hatch.voice.call.start","call_id":"c-1","call_media_type":"audio","device_id":"gadget-a1b2c3","proactive_greeting_enabled":false,"screen":false}');
  assert.equal(endCallConfirmed({ ok: true, result: { ok: true } }), true);
  assert.equal(endCallConfirmed({ ok: true }), true);
  assert.equal(endCallConfirmed({ ok: true, result: { ok: false } }), false);
  assert.equal(endCallConfirmed({ ok: false, result: { ok: true } }), false);
  assert.equal(endCallConfirmed("ok"), false);
});

test("call: a voice-only session with app_id=hatch-web, the admission and offer as the SDK sends them, the reply streamed, the end-call confirmed", async () => {
  const { fake, md, logs } = world();
  const s = sinks();
  const r = await md.call(question(1000), s.opts);
  // the connection: app_id in the upgrade URL, no control stream, no link.register
  assert.equal(fake.log.upgrades.length, 1);
  assert.equal(fake.log.upgrades[0].app_id, "hatch-web");
  assert.equal(fake.log.upgrades[0].vm_id, VM_ID);
  assert.equal(fake.log.register.length, 0, "no link.register on the call's connection");
  assert.equal(fake.log.requests.filter((q) => q.path === "/api/gadget/control").length, 0);
  // the request
  const c = fake.log.calls[0];
  assert.match(c.query_call_id, UUID4);
  assert.equal(c.path, "/voice/realtime?call_id=" + c.query_call_id);
  assert.equal(c.service, 0, "daemon service");
  assert.equal(c.content_type, "application/x-ndjson; charset=utf-8");
  assert.equal(c.accept, "application/x-ndjson");
  assert.equal(c.x_app_id, "hatch-web");
  assert.equal(c.first_end, false, "the body stays open");
  assert.equal(c.first_body,
    `{"type":"hatch.voice.call.start","call_id":"${c.query_call_id}","call_media_type":"audio","device_id":"${NODE_ID}","proactive_greeting_enabled":false,"screen":false}\n` +
    '{"type":"hatch.voice.capability.offer","end_call_stop":1}\n', "admission + offer, esp32 order, no device class");
  assert.ok(!/"device"/.test(c.first_body));
  // the appends: 960 samples of PCM16LE, base64, one JSON line each
  assert.ok(c.appends.length >= 25, c.appends.length + " appends");
  for (const a of c.appends) { assert.equal(a.keys, "type,audio"); assert.equal(a.bytes, 1920); assert.equal(a.line_bytes, 2608); }
  assert.ok(c.appends.slice(0, 25).every((a) => a.nonzero), "1 s of question = 25 frames");
  assert.ok(c.appends.slice(25).every((a) => !a.nonzero), "then silence");
  assert.equal(c.halfClosed, true, "the media was half-closed after the confirmed end-call");
  // what came back
  assert.equal(r.live, true);
  assert.equal(r.reason, "reply_done");
  assert.equal(s.samples, 2000 * 24, "2 s of 24 kHz reply audio, as the fake sent it");
  assert.equal(r.audioMs, 2000);
  assert.equal(r.audioBadFormat, 1, "the 16 kHz delta is left out");
  assert.equal(r.audioDuplicate, 1, "the old-form copy of the first delta is left out");
  assert.ok(r.silenceDropped >= 1, "quiet keepalive audio outside the reply is left out");
  assert.equal(r.longLines, 1, "the 33 KiB line is skipped");
  assert.equal(r.text, CALL_REPLY_TEXT);
  assert.equal(r.heard, CALL_HEARD_TEXT);
  assert.deepEqual(s.texts.filter((x) => x.final && x.role === "assistant").map((x) => x.t), [CALL_REPLY_TEXT]);
  for (const t of ["hatch.voice.session", "input_audio_buffer.speech_started", "response.created", "continuous_audio_video.delta", "response.done", "hatch.voice.turn_settled"]) assert.ok(s.events.includes(t), "onEvent heard " + t);
  assert.ok(r.timing.live_ms >= 0 && r.timing.first_event_ms >= 0 && r.timing.first_audio_after_speech_ms >= 0 && r.timing.open_ms >= 0);
  // the end-call
  assert.equal(fake.log.endCalls.length, 1);
  const e = fake.log.endCalls[0];
  assert.equal(e.body.call_id, c.query_call_id);
  assert.equal(e.body.thread_id, CALL_THREAD_ID);
  assert.equal(e.content_type, "application/json");
  for (const k of ["call_started_at", "call_ended_at"]) assert.match(e.body[k], /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/);
  assert.ok(Date.parse(e.body.call_ended_at) > Date.parse(e.body.call_started_at));
  assert.equal(r.endConfirmed, true); assert.equal(r.endStatus, 200);
  assert.equal(r.callId.length, 5, "only a masked call id comes back");
  assert.equal(md.status().session_open, false, "the control session was not opened for the call");
  noSecrets(logs, fake);
});

test("call: appends are paced to real time at most 1 s ahead, the 1 s tail and then silence until the reply", async () => {
  const { fake, md } = world({ callQuietFrames: 45 });   // the fake answers 1.8 s after the speech: past the tail
  const r = await md.call(question(3000), sinks().opts);
  const a = fake.log.calls[0].appends;
  let samples = 0;
  for (const x of a) {
    samples += FRAME_SAMPLES;
    assert.ok(samples <= (1000 + x.at) * 24 + FRAME_SAMPLES, `at ${x.at} ms: ${samples} samples is more than 1 s ahead`);
  }
  const speech = a.filter((x) => x.nonzero);
  assert.equal(speech.length, 75);
  const lastSpeech = speech[speech.length - 1].at;
  assert.ok(lastSpeech >= 3000 - 1000 - 120, "not faster than real time: the last speech frame at " + lastSpeech + " ms");
  assert.ok(lastSpeech <= 3000 - 1000 + 600, "not much slower: " + lastSpeech + " ms");
  assert.ok(a.length >= 75 + 25 + 20, "silence went on after the 1 s tail (" + a.length + " appends)");
  assert.equal(r.reason, "reply_done");
  assert.equal(r.audioMs, 2000);
});

test("call: no reply -> it ends at the time limit, with the end-call", async () => {
  const { fake, md } = world({ callQuietFrames: 100000 });
  const t0 = Date.now();
  const r = await md.call(question(500), Object.assign(sinks().opts, { limitMs: 1500 }));
  assert.equal(r.reason, "time_limit");
  assert.ok(Date.now() - t0 < 6000);
  assert.equal(r.audioMs, 0);
  assert.equal(fake.log.endCalls.length, 1);
  assert.equal(r.endConfirmed, true);
});

test("call: refused with HTTP 403 -> a clear error before live, and the end-call is still sent", async () => {
  const { fake, md, logs } = world({ callMode: "refuse" });
  const err = await md.call(question(500), sinks().opts).then(() => null, (e) => e);
  assert.ok(err, "it rejects");
  assert.equal(err.status, 403); assert.equal(err.beforeLive, true); assert.equal(err.asleep, false);
  assert.match(err.message, /did not take the call \(HTTP 403\)/);
  assert.equal(fake.log.endCalls.length, 1, "end-call after a refusal too (esp32 harness)");
  assert.equal(fake.log.endCalls[0].body.call_id, fake.log.calls[0].query_call_id);
  assert.equal(fake.log.calls[0].appends.length, 0, "no audio before live");
  assert.equal(md.status().last.ok, false);
  noSecrets(logs, fake);
});

test("call: an error event or a readiness for another call before live -> rejected, the server's message is not shown", async () => {
  for (const mode of ["error", "mismatch"]) {
    const { fake, md, logs } = world({ callMode: mode });
    const err = await md.call(question(300), sinks().opts).then(() => null, (e) => e);
    assert.ok(err && err.beforeLive, mode);
    assert.equal(err.status, null);
    if (mode === "error") { assert.equal(err.code, "backend_unavailable"); assert.ok(!err.message.includes("SECRET")); }
    else assert.match(err.message, /did not match/);
    assert.equal(fake.log.calls[0].appends.length, 0);
    assert.equal(fake.log.endCalls.length, 1);
    noSecrets(logs, fake);
  }
});

test("call: the VM asleep (upgrade 502, or WearPro's error 13) -> asleep:true before live", async () => {
  for (const code of [502, 13]) {
    const { fake, md } = world({ asleep: "call", asleepCode: code });
    const err = await md.call(question(300), sinks().opts).then(() => null, (e) => e);
    assert.ok(err, "rejects");
    assert.equal(err.asleep, true, code + ": " + err.message);
    assert.equal(err.beforeLive, true);
    if (code === 502) assert.equal(err.status, 502);
    assert.equal(fake.log.endCalls.length, 0, "no connection, so no end-call");
  }
});

test("call: an end-call that is not confirmed -> the connection is closed; the control session is left alone", async () => {
  const { fake, md } = world({ callEndAnswer: { ok: false, error: "nope" } });
  assert.equal(await md.warm(5000), true);
  const r = await md.call(question(500), sinks().opts);
  assert.equal(r.endConfirmed, false);
  assert.equal(fake.log.endCalls.length, 1);
  await sleep(50);
  assert.equal(fake.conns.length, 2);
  assert.equal(fake.conns[1].closed, true, "the call's connection is gone");
  assert.equal(md.status().session_open, true, "the control session still runs");
  assert.equal(fake.log.register.length, 1, "only the control session registered");
  assert.equal(fake.log.upgrades[0].app_id, null, "the control session has no app_id");
  md.close();
});
