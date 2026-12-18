// Copyright (c) Meta Platforms, Inc. and affiliates.
// Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
// Modified: ported from the Muse Gadgets SDK to JavaScript for this project (see THIRD_PARTY_NOTICES.md).
// One realtime voice call ("live voice call") as a probe: a JS port of the parts of the Muse Gadgets SDK
// linux/src/musegadget/voice_call.py and esp32/components/muse/muse_voice_call_core.c / muse_voice_call.cpp
// (Apache-2.0, Meta) that a single spoken question needs (private_notes).
//
// The wire, on a voice-only Noise session (upgrade URL with app_id=hatch-web, no link.register):
//   POST /voice/realtime?call_id=<uuid4>, Content-Type application/x-ndjson; charset=utf-8, body left open:
//     up:   the admission record and the capability offer (in the request frame, end_body false, as
//           the esp32 client sends them), then input_audio_buffer.append lines: 960 samples (40 ms) of
//           24 kHz mono PCM16LE, base64, paced to real time at most leadMs (1 s) ahead from "live"
//           (muse_vc_uplink_may_send). Nothing is sent before hatch.voice.session (live).
//     down: NDJSON server events; lines over 32 KiB are skipped, unknown types ignored.
//   POST /voice/end-call {call_id, call_started_at, call_ended_at, thread_id?} on every way out while the
//   connection is up; {"ok":true,"result":{"ok":true}} confirms it. Not confirmed: the caller drops the
//   connection (the VM ends the call when the connection goes).
//
// The question is a WAV (the watch's 8 kHz 16-bit mono), upsampled to 24 kHz (linear interpolation),
// then tailMs (1 s) of silence (the push-to-talk turn tail), then silence every 40 ms until the reply is
// done (response.done / turn_settled, then a short linger for late audio), Muse stops the call, or the
// time limit. The reply audio goes to onAudio(Int16Array of 24 kHz samples) as it comes: nothing of it is
// kept here. Transcripts go to onText(text, {role, final}); onEvent(type) hears every event type.
//
// Never logged: transcripts, error messages from the server (they may hold speech), tokens, the call id
// (masked to its first 4 characters).

import { utf8Encode, utf8Decode, b64Encode, b64Decode, concat, EMPTY } from "./bytes.js";
import { uuid4 } from "./random.js";
import { withTimeout } from "./link.js";
import { safeError } from "./redact.js";

export const REALTIME_PATH = "/voice/realtime";
export const END_CALL_PATH = "/voice/end-call";
export const CALL_APP_ID = "hatch-web";            // esp32 Kconfig MUSE_REALTIME_VOICE_APP_ID default
export const WIRE_RATE = 24000;
export const FRAME_SAMPLES = 960;                  // MUSE_VC_FRAME: 40 ms at 24 kHz
export const FRAME_MS = 40;
export const MAX_LINE_BYTES = 32 * 1024;           // MUSE_VC_LINE_MAX: longer downlink lines are skipped
const MAX_APPENDS_PER_TICK = 8;                    // muse_voice_call.cpp: at most 8 appends a poll
const AUDIBLE_PEAK = 256;                          // MUSE_VC_AUDIBLE_PEAK: the server's keepalive silence is below it
export const CAPABILITY_OFFER = { type: "hatch.voice.capability.offer", end_call_stop: 1 };
// a socket or upgrade refusal that means the VM is asleep (2026-12-13/15 error 13; SDK commit d2d33af: 502/503/504)
export const ASLEEP_RE = /error 13|Permission denied|HTTP 50[234]|error 50[234]|status 50[234]/;

export class CallError extends Error {
  constructor(message, { status = null, asleep = false, beforeLive = true, code = null } = {}) {
    super(message);
    this.status = status; this.asleep = !!asleep; this.beforeLive = beforeLive; this.code = code;
  }
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((a, b) => { resolve = a; reject = b; });
  promise.catch(() => {});
  return { promise, resolve, reject };
}

const u16 = (b, o) => b[o] | (b[o + 1] << 8);
const u32 = (b, o) => (b[o] | (b[o + 1] << 8) | (b[o + 2] << 16) | (b[o + 3] << 24)) >>> 0;
const tag = (b, o) => String.fromCharCode(b[o], b[o + 1], b[o + 2], b[o + 3]);

/** RIFF/WAVE, PCM 16-bit mono -> { rate, off, n } (n samples of PCM16LE from byte off). Throws CallError. */
export function parseWav(b) {
  if (!b || b.length < 12 || tag(b, 0) !== "RIFF" || tag(b, 8) !== "WAVE") throw new CallError("the question is not a RIFF/WAVE file");
  let o = 12, fmt = null, data = null;
  while (o + 8 <= b.length) {
    const id = tag(b, o), size = u32(b, o + 4), body = o + 8;
    if (id === "fmt " && size >= 16 && body + 16 <= b.length) fmt = { format: u16(b, body), channels: u16(b, body + 2), rate: u32(b, body + 4), bits: u16(b, body + 14) };
    else if (id === "data") { data = { off: body, len: Math.min(size, b.length - body) }; break; }
    o = body + size + (size & 1);
  }
  if (!fmt || !data) throw new CallError("the question WAV has no fmt or data chunk");
  if ((fmt.format !== 1 && fmt.format !== 0xfffe) || fmt.bits !== 16 || fmt.channels !== 1) throw new CallError("the question must be 16-bit mono PCM");
  if (!(fmt.rate >= 4000 && fmt.rate <= 48000)) throw new CallError("the question's sample rate is out of range");
  return { rate: fmt.rate, off: data.off, n: data.len >> 1 };
}

/**
 * Lazy upsampler WAV PCM16 (rate) -> 24 kHz, one 960-sample frame at a time (linear interpolation; the
 * esp32 client resamples 16 -> 24 kHz the same way, muse_vc_resample). The position is exact
 * (m * rate / 24000), so nothing drifts. frame(out) fills out (1920 bytes LE) and returns how many of the
 * 960 samples were speech (the rest is zero after the end).
 */
export function wavUpsampler(b, { rate, off, n }) {
  const outN = Math.floor(n * WIRE_RATE / rate);
  let m = 0;
  const at = (i) => { const x = b[off + 2 * i] | (b[off + 2 * i + 1] << 8); return x & 0x8000 ? x - 0x10000 : x; };
  return {
    outN,
    frames: Math.ceil(outN / FRAME_SAMPLES),
    frame(out) {
      let speech = 0;
      for (let k = 0; k < FRAME_SAMPLES; k++, m++) {
        let v = 0;
        if (m < outN) {
          const num = m * rate, i = Math.floor(num / WIRE_RATE), f = (num - i * WIRE_RATE) / WIRE_RATE;
          const a = at(i), c = i + 1 < n ? at(i + 1) : a;
          v = Math.round(a + (c - a) * f);
          speech++;
        }
        out[2 * k] = v & 255; out[2 * k + 1] = (v >> 8) & 255;
      }
      return speech;
    },
  };
}

const APPEND_HEAD = '{"type":"input_audio_buffer.append","audio":"';
const APPEND_TAIL = '"}\n';
/** One append line (esp32 APPEND_HEAD + base64 + APPEND_TAIL) as bytes. */
export function appendLine(pcmBytes) { return utf8Encode(APPEND_HEAD + b64Encode(pcmBytes) + APPEND_TAIL); }

/** The admission record, in the esp32 order (muse_vc_admission): no device class (#344), screen:false. */
export function admissionRecord(callId, deviceId) {
  const r = { type: "hatch.voice.call.start", call_id: callId, call_media_type: "audio" };
  if (deviceId) r.device_id = deviceId;
  r.proactive_greeting_enabled = false;
  r.screen = false;
  return r;
}

/** {"ok":true,"result":{"ok":true}} (esp32 end_call_confirmed: either true, neither false). */
export function endCallConfirmed(resp) {
  if (!resp || typeof resp !== "object") return false;
  const ok = resp.ok, inner = resp.result && typeof resp.result === "object" ? resp.result.ok : undefined;
  return (ok === true || inner === true) && ok !== false && inner !== false;
}

const iso = (ms) => new Date(ms).toISOString();   // RFC 3339 UTC with milliseconds
const shortCode = (c) => (typeof c === "string" ? c.replace(/[^A-Za-z0-9_.-]/g, "").slice(0, 40) : "");

/**
 * runVoiceCall({ link, wav, deviceId, rng, log, onEvent, onAudio, onText, ...limits })
 *   link: an open LinkSession (register:false, app_id=hatch-web in its URL)
 * Resolves (once the call was live) with
 *   { live: true, reason, callId (masked), sessionId: bool, audioMs, audioDeltas, framesSent, speechFrames,
 *     speechMs, endConfirmed, endStatus, advisoryErrors, text, heard, timing: { head_ms, first_event_ms,
 *     live_ms, first_audio_ms, first_audio_after_speech_ms, end_call_ms, total_ms }, ... counters }
 * Rejects before live with CallError { status, asleep, beforeLive: true, code } (the end-call is still sent).
 * reason: reply_done | remote_stop | remote_end | time_limit | session_dead | stream_lost.
 * Limits: limitMs (25 s from live; never less than the speech + tail), headTimeoutMs 30 s, readyTimeoutMs
 * 40 s (esp32), endCallTimeoutMs 10 s, drainMs 5 s, leadMs 1 s, tailMs 1 s, settleWaitMs 3 s (response.done
 * with a turn still open), lingerMs 400 (late audio after the reply is done).
 */
export async function runVoiceCall({ link, wav, deviceId = "", rng, log = () => {}, onEvent = null, onAudio = null, onText = null,
  limitMs = 25000, headTimeoutMs = 30000, readyTimeoutMs = 40000, tailMs = 1000, leadMs = 1000, paceRate = 1,
  endCallTimeoutMs = 10000, drainMs = 5000, settleWaitMs = 3000, lingerMs = 400 } = {}) {
  const now = () => Date.now();
  const src = parseWav(wav);
  const up = wavUpsampler(wav, src);
  const callId = uuid4(rng || link.provider);
  const mask = callId.slice(0, 4) + "…";
  const t0 = now();
  const timing = {};
  const res = {
    live: false, reason: "", callId: mask, sessionId: false, thread: false,
    audioMs: 0, audioSamples: 0, audioDeltas: 0, audioBadFormat: 0, audioDuplicate: 0, audioBeforeLive: 0, silenceDropped: 0,
    framesSent: 0, speechFrames: up.frames, speechMs: Math.round(up.outN / (WIRE_RATE / 1000)), tailFrames: Math.ceil(tailMs / FRAME_MS),
    responses: 0, speechStarted: 0, suppressed: 0, badLines: 0, longLines: 0, advisoryErrors: 0, events: 0,
    endConfirmed: false, endStatus: null, text: "", heard: "", timing,
  };
  const quiet = (name, f) => { if (typeof f !== "function") return () => {}; let said = false; return (...a) => { try { f(...a); } catch (e) { if (!said) { said = true; log(`call ${mask}: ${name} threw: ${safeError(e)}`); } } }; };
  const emitEvent = quiet("onEvent", onEvent), emitAudio = quiet("onAudio", onAudio), emitText = quiet("onText", onText);

  // ---- state
  let live = false, liveAt = 0, threadId = null, finishing = false, held = false;
  let audioKind = null, responseOpen = false, respDone = false, turnSettled = false;
  const openTurns = new Set();
  let finals = [], cur = "";
  let lingerTimer = null, settleTimer = null, limitTimer = null, pumpTimer = null;
  let sent = 0, paceBase = 0, paceSent = 0, speechLeft = up.frames, tailLeft = res.tailFrames, lastSpeechAt = 0, speechDone = up.frames === 0;
  const ready = deferred(), finished = deferred();
  let duplex = null, admissionSent = false, startedWall = 0, tReq = 0;

  const clearTimers = () => {
    for (const t of [lingerTimer, settleTimer, limitTimer, pumpTimer]) if (t) clearTimeout(t);
    lingerTimer = settleTimer = limitTimer = pumpTimer = null;
  };
  const finish = (reason) => {
    if (finishing) return;
    finishing = true; res.reason = reason;
    clearTimers();
    finished.resolve(reason);
  };
  const cancelLinger = () => {
    if (lingerTimer) { clearTimeout(lingerTimer); lingerTimer = null; }
    if (settleTimer) { clearTimeout(settleTimer); settleTimer = null; }
  };
  const startLinger = () => { if (!lingerTimer && !finishing) lingerTimer = setTimeout(() => { lingerTimer = null; finish("reply_done"); }, lingerMs); };
  // The reply is done: a turn settled with nothing pending, or a response finished with no turn open
  // (or a turn still open settleWaitMs after it). Only after all of the question went up.
  const checkDone = () => {
    if (!live || finishing || !speechDone || responseOpen) return;
    if (turnSettled) { startLinger(); return; }
    if (!respDone) return;
    if (!openTurns.size) { startLinger(); return; }
    if (!settleTimer) settleTimer = setTimeout(() => { settleTimer = null; if (respDone && !responseOpen) startLinger(); }, settleWaitMs);
  };

  // ---- downlink
  const onAudioEvent = (ev, kind) => {
    if (!live) { res.audioBeforeLive++; return; }
    if (finishing) return;
    let b64;
    if (kind === "cavd") {
      const ad = ev.audio_delta;
      if (ad == null) return;
      if (typeof ad !== "object") { res.audioBadFormat++; return; }
      const f = ad.format;
      if (f != null && (typeof f !== "object" || (f.rate != null && f.rate !== WIRE_RATE) || (f.type != null && f.type !== "" && f.type !== "audio/pcm"))) { res.audioBadFormat++; return; }
      if (ad.num_channels != null && ad.num_channels !== 1) { res.audioBadFormat++; return; }
      b64 = ad.audio_frames;
    } else b64 = ev.delta;
    if (typeof b64 !== "string" || !b64.length) { res.audioBadFormat++; return; }
    if (audioKind && audioKind !== kind) { res.audioDuplicate++; return; }   // both forms: the first heard wins (hands-free rule)
    const u8 = b64Decode(b64);
    if (!u8 || (u8.length & 1)) { res.audioBadFormat++; return; }
    const n = u8.length >> 1, pcm = new Int16Array(n);
    let peak = 0;
    for (let i = 0; i < n; i++) {
      let x = u8[2 * i] | (u8[2 * i + 1] << 8);
      if (x & 0x8000) x -= 0x10000;
      pcm[i] = x;
      const a = x < 0 ? -x : x;
      if (a > peak) peak = a;
    }
    // the server streams quiet keepalive frames all call long: outside a response they are not the reply
    if (peak < AUDIBLE_PEAK && !responseOpen) { res.silenceDropped++; return; }
    audioKind = kind;
    if (!res.audioDeltas) {
      timing.first_audio_ms = now() - liveAt;
      if (lastSpeechAt) timing.first_audio_after_speech_ms = now() - lastSpeechAt;
    }
    res.audioDeltas++; res.audioSamples += n;
    emitAudio(pcm);
  };

  const onLine = (line) => {
    const text = utf8Decode(line).trim();
    if (!text) return;
    let ev;
    try { ev = JSON.parse(text); } catch (e) { res.badLines++; return; }
    if (!ev || typeof ev !== "object" || typeof ev.type !== "string") { res.badLines++; return; }
    const type = ev.type;
    res.events++;
    if (timing.first_event_ms == null) timing.first_event_ms = now() - tReq;
    emitEvent(type);
    switch (type) {
      case "hatch.voice.session": {
        if (live) return;
        const sid = ev.session_id;
        if (ev.call_id !== callId || typeof sid !== "string" || !sid.trim()) { ready.reject(new CallError("the call's readiness did not match this call")); return; }
        if (typeof ev.thread_id === "string" && ev.thread_id.trim()) threadId = ev.thread_id;
        res.sessionId = true; res.thread = !!threadId;
        live = true; ready.resolve();
        return;
      }
      case "continuous_audio_video.delta": onAudioEvent(ev, "cavd"); return;
      case "response.output_audio.delta": onAudioEvent(ev, "legacy"); return;
      case "input_audio_buffer.speech_started":
        res.speechStarted++;
        respDone = false; turnSettled = false; cancelLinger();   // new speech: a new turn is coming
        return;
      case "response.created":
        res.responses++; responseOpen = true; respDone = false; cancelLinger();
        return;
      case "response.done": case "response.completed": {
        responseOpen = false;
        const st = ev.response && typeof ev.response === "object" ? ev.response.status : null;
        if (st !== "cancelled") respDone = true;   // a cancelled response leaves the call going
        checkDone();
        return;
      }
      case "hatch.voice.turn_started": {
        const id = typeof ev.submission_message_id === "string" ? ev.submission_message_id : "";
        if (!openTurns.has(id)) openTurns.add(id);
        turnSettled = false; cancelLinger();
        return;
      }
      case "hatch.voice.turn_settled": {
        const pending = ev.async_handoffs_pending;
        if (typeof pending === "number" && pending > 0) return;   // a boundary that waits for the user
        openTurns.clear(); turnSettled = true;
        checkDone();
        return;
      }
      case "hatch.voice.input_suppressed": res.suppressed++; return;
      case "hatch.voice.switch_input_hold":
        if (typeof ev.held === "boolean" && ev.held !== held) { held = ev.held; if (!held) { paceBase = now(); paceSent = sent; } }
        return;
      case "response.output_audio_transcript.delta":
        if (typeof ev.delta === "string" && ev.delta) { cur += ev.delta; emitText(ev.delta, { role: "assistant", final: false }); }
        return;
      case "response.output_audio_transcript.done":
        if (typeof ev.transcript === "string") { finals.push(ev.transcript); cur = ""; emitText(ev.transcript, { role: "assistant", final: true }); }
        return;
      case "conversation.item.input_audio_transcription.completed":
        if (typeof ev.transcript === "string") { res.heard += ev.transcript; emitText(ev.transcript, { role: "user", final: true }); }
        return;
      case "conversation.item.added": {
        const it = ev.item;
        if (it && typeof it === "object" && it.type === "session_control" && String(it.name || "").trim().toLowerCase() === "stop") {
          if (live) finish("remote_stop");
        }
        return;
      }
      case "error": {
        const code = shortCode(ev.error && typeof ev.error === "object" ? ev.error.code : "");
        if (!live) { ready.reject(new CallError(`the call failed before it was live (error ${code || "?"})`, { code: code || null })); return; }
        if (code === "session_dead") { finish("session_dead"); return; }
        res.advisoryErrors++;   // an operation error; the call goes on (the message is never logged)
        return;
      }
      default: return;   // session.created, speech_stopped and anything new: ignored
    }
  };

  let pend = EMPTY, skipping = false;
  const onData = (d) => {
    let start = 0;
    for (let i = 0; i < d.length; i++) {
      if (d[i] !== 10) continue;
      if (skipping) res.longLines++;
      else {
        const part = d.subarray(start, i);
        const line = pend.length ? concat(pend, part) : part;
        if (line.length > MAX_LINE_BYTES) res.longLines++;
        else { try { onLine(line); } catch (e) { res.badLines++; } }
      }
      pend = EMPTY; skipping = false; start = i + 1;
    }
    if (start < d.length && !skipping) {
      pend = concat(pend, d.subarray(start));
      if (pend.length > MAX_LINE_BYTES) { pend = EMPTY; skipping = true; }
    }
  };

  // ---- uplink: paced appends
  const frameBytes = new Uint8Array(FRAME_SAMPLES * 2);
  const silenceLine = appendLine(new Uint8Array(FRAME_SAMPLES * 2));
  const perSend = Math.max(1, Math.floor((link.chunkBytes || 16384) / silenceLine.length));
  const pump = () => {
    pumpTimer = null;
    if (finishing || !duplex) return;
    if (!held) {
      // muse_vc_uplink_may_send: at most leadMs ahead of real time since live (or since the hold ended)
      const allowed = paceSent + (leadMs + (now() - paceBase) * paceRate) * (WIRE_RATE / 1000);
      const lines = [];
      while (sent + FRAME_SAMPLES <= allowed && lines.length < MAX_APPENDS_PER_TICK) {
        if (speechLeft > 0) {
          up.frame(frameBytes);
          lines.push(appendLine(frameBytes));
          speechLeft--;
        } else {
          if (tailLeft > 0) tailLeft--;
          lines.push(silenceLine);
        }
        sent += FRAME_SAMPLES; res.framesSent++;
      }
      for (let i = 0; i < lines.length; i += perSend) {
        const chunk = perSend === 1 ? lines[i] : concat(...lines.slice(i, i + perSend));
        duplex.send(chunk).catch(() => {});   // a failed send ends the session; the stream's end says so
      }
      if (!speechDone && speechLeft === 0) { speechDone = true; lastSpeechAt = now(); timing.speech_sent_ms = lastSpeechAt - liveAt; checkDone(); }
    }
    if (!finishing) pumpTimer = setTimeout(pump, FRAME_MS);
  };

  // ---- end: end-call always (when the admission went out and the connection is up)
  const cleanup = async () => {
    clearTimers();
    finishing = true;
    const resetMedia = async () => { if (duplex && !duplex.stream.ended) { try { await duplex.reset("call ended"); } catch (e) { /* gone */ } } };
    if (!live) await resetMedia();   // not live or failed: the media goes at once, the end-call still goes
    if (admissionSent && !link.closed) {
      const te = now();
      const ended = Math.max(now(), startedWall + 1);
      const body = { call_id: callId, call_started_at: iso(startedWall), call_ended_at: iso(ended) };
      if (threadId) body.thread_id = threadId;
      try {
        const r = await link.request("POST", END_CALL_PATH, {
          body: utf8Encode(JSON.stringify(body)),
          headers: link.headers([{ key: "Content-Type", value: "application/json" }]),
          timeoutMs: endCallTimeoutMs,
        });
        res.endStatus = r.status;
        res.endConfirmed = !!r.ok && endCallConfirmed(r.response);
      } catch (e) { res.endError = safeError(e).slice(0, 80); }
      timing.end_call_ms = now() - te;
    }
    if (live && duplex && !duplex.stream.ended) {
      if (res.endConfirmed && !link.closed) {
        // half-close the media and give its end drainMs, then reset (esp32 muse_vc_call_end order)
        try { await duplex.halfClose(); } catch (e) { /* gone */ }
        try { await withTimeout(duplex.stream.done.promise, drainMs, "the call's media end"); } catch (e) { /* reset below */ }
      }
      await resetMedia();
    }
    // not confirmed: drop the connection, so the VM ends the call (muse_voice_call.cpp s_drop)
    if (!res.endConfirmed && !link.closed) link.close();
  };

  // ---- the call
  const headers = link.headers([
    { key: "Content-Type", value: "application/x-ndjson; charset=utf-8" },
    { key: "Accept", value: "application/x-ndjson" },
  ]);
  const first = utf8Encode(JSON.stringify(admissionRecord(callId, deviceId)) + "\n" + JSON.stringify(CAPABILITY_OFFER) + "\n");
  let failure = null;
  try {
    tReq = now(); startedWall = Date.now();
    try {
      duplex = await link.openDuplex("POST", `${REALTIME_PATH}?call_id=${callId}`, { body: first, headers, onData });
    } catch (e) {
      throw new CallError(`the call could not be placed: ${safeError(e)}`, { asleep: ASLEEP_RE.test(safeError(e)) });
    }
    admissionSent = true;
    const stream = duplex.stream;
    stream.done.promise.then(() => {
      if (pend.length && !skipping) { try { onLine(pend); } catch (e) { /* bad line */ } pend = EMPTY; }
      if (!live) ready.reject(new CallError("the call's stream ended before it was live"));
      else finish("remote_end");
    }, (e) => {
      if (!live) ready.reject(new CallError(`the call's stream failed before it was live: ${safeError(e)}`, { asleep: ASLEEP_RE.test(safeError(e)) }));
      else { res.streamError = safeError(e).slice(0, 80); finish("stream_lost"); }
    });
    try {
      await withTimeout(stream.ready.promise, headTimeoutMs, "the call's answer");
    } catch (e) {
      throw e instanceof CallError ? e : new CallError(`Muse did not answer the call (${safeError(e)})`);
    }
    timing.head_ms = now() - tReq;
    log(`call ${mask}: HTTP ${stream.status} after ${timing.head_ms} ms`);
    if (stream.status < 200 || stream.status >= 300) {
      throw new CallError(`Muse did not take the call (HTTP ${stream.status})`, { status: stream.status, asleep: stream.status >= 502 && stream.status <= 504 });
    }
    try {
      await withTimeout(ready.promise, readyTimeoutMs, "the call's readiness");
    } catch (e) {
      throw e instanceof CallError ? e : new CallError(`Muse did not answer the call (${safeError(e)})`);
    }
    liveAt = now(); paceBase = liveAt; paceSent = 0;
    res.live = true;
    timing.live_ms = liveAt - tReq;
    log(`call ${mask}: live after ${timing.live_ms} ms; question ${res.speechMs} ms (${up.frames} frames)`);
    limitTimer = setTimeout(() => { limitTimer = null; finish("time_limit"); }, Math.max(limitMs, res.speechMs + tailMs));
    pump();
    await finished.promise;
  } catch (e) {
    failure = e instanceof CallError ? e : new CallError(safeError(e));
  } finally {
    await cleanup();
  }
  res.text = finals.join("") + cur;
  res.audioMs = Math.round(res.audioSamples / (WIRE_RATE / 1000));
  timing.total_ms = now() - t0;
  log(`call ${mask}: ${failure ? "failed before it was live: " + failure.message : "ended (" + res.reason + ")"}; ${res.framesSent} frames up, ` +
    `${res.audioMs} ms of reply audio in ${res.audioDeltas} deltas, ${res.events} events; end-call ${res.endConfirmed ? "confirmed" : "not confirmed"}` +
    (res.endStatus != null ? ` (HTTP ${res.endStatus})` : res.endError ? ` (${res.endError})` : admissionSent ? "" : " (not sent: no connection)"));
  if (failure) {
    failure.endConfirmed = res.endConfirmed;
    failure.timing = timing;
    throw failure;
  }
  return res;
}
