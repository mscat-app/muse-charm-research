// Copyright (c) Meta Platforms, Inc. and affiliates.
// Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
// Modified: ported from the Muse Gadgets SDK to JavaScript for this project (see THIRD_PARTY_NOTICES.md).
// One control session with a Muse VM: a JS port of the parts of the SDK's
// linux/src/musegadget/link_client.py (Apache-2.0, Meta) that a relay needs.
//
// WebSocket /v1/noise?vm_id=... with "Authorization: Bearer <vm token>" on the
// upgrade, Noise XX handshake (empty payloads), then:
//   - POST /api/gadget/control (service "gadget", never-ending body) carrying
//     u32-LE-length-prefixed JSON both ways: link.register out, its ack and
//     link.invoke / link.unpaired in;
//   - POST /chat/stream (daemon) for send_chat / send_voice;
//   - POST /chat/subscribe (daemon) NDJSON chat events;
//   - GET /api/voice/tts-stream?message_id=... (daemon) MP3.
//
// This relay registers NO commands and answers every link.invoke with an
// error: Muse gets no control over anything through it.

import { NoiseTransport, NoiseXXInitiator, concat } from "./noise.js";

export const NOISE_PATH = "/v1/noise";
export const CONTROL_PATH = "/api/gadget/control";
export const CHAT_PATH = "/chat/stream";
export const APP_ID = "musegadget"; // link_client.py APP_ID, sent as x-app-id
const MAX_INBOUND_MESSAGE = 4 * 1024 * 1024;
const MAX_CONTROL_MESSAGE_BYTES = 256 * 1024;
const MAX_RESPONSE_BYTES = 1024 * 1024;
const MAX_CHAT_EVENT_BYTES = 256 * 1024;
const MAX_TTS_BYTES = 8 * 1024 * 1024;
const MAX_INLINE_REQUEST_BYTES = 64 * 1024;
const REQUEST_CHUNK_BYTES = 16 * 1024;
export const MAX_VOICE_BYTES = 2 * 1024 * 1024;

const te = new TextEncoder();
const td = new TextDecoder();

/** JSON as Python's json.dumps(obj, separators=(",", ":")) writes it (ensure_ascii). */
export function pyJson(obj) {
  return JSON.stringify(obj).replace(/[\u0080-\uffff]/g, (c) => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"));
}

export function encodeMessage(obj) {
  const data = te.encode(pyJson(obj));
  const out = new Uint8Array(4 + data.length);
  new DataView(out.buffer).setUint32(0, data.length, true);
  out.set(data, 4);
  return out;
}

export class MessageDecoder {
  constructor() { this.buf = new Uint8Array(0); }
  feed(data) {
    this.buf = concat(this.buf, data);
    const out = [];
    while (this.buf.length >= 4) {
      const len = new DataView(this.buf.buffer, this.buf.byteOffset, 4).getUint32(0, true);
      if (len > MAX_INBOUND_MESSAGE) throw new Error(`inbound message too large: ${len}`);
      if (this.buf.length < 4 + len) break;
      const raw = this.buf.slice(4, 4 + len);
      this.buf = this.buf.slice(4 + len);
      if (!raw.length) continue; // keepalive
      try {
        const m = JSON.parse(td.decode(raw));
        if (m && typeof m === "object" && !Array.isArray(m)) out.push(m);
      } catch { /* malformed: dropped, as the SDK does */ }
    }
    return out;
  }
}

// encodeURIComponent leaves exactly A-Za-z0-9 and -_.!~*'() alone, like the SDK's
// quote(vm_id, safe="-_.!~*'()").
export function noiseUrl(base, vmId) {
  return `${base}${NOISE_PATH}?vm_id=${encodeURIComponent(vmId)}`;
}

export class HttpStreamError extends Error {
  constructor(status, path) { super(`Muse request ${path} failed: HTTP ${status}`); this.status = status; this.path = path; }
}

/** Device description for link.register (link_client.py DeviceDescription.register_params). */
export function registerParams({ nodeId, displayName, version, modelId, modelName }) {
  if (!/^[a-z0-9-]{1,64}$/.test(modelId)) throw new Error("model_id must be 1 to 64 lowercase letters, digits and hyphens");
  if (!/^[ !#-[\]-~]{1,128}$/.test(modelName)) throw new Error("model_name must be printable ASCII without \" or \\");
  return {
    node_id: nodeId,
    display_name: displayName,
    platform: "linux", // what the SDK's internet gadget sends; see README "unsure"
    version,
    device_family: "gadget",
    model_id: modelId,
    metadata: { model_name: modelName },
    is_wakeup_supported: false,
    commands_v2: {}, // no commands at all
  };
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((a, b) => { resolve = a; reject = b; });
  promise.catch(() => {});
  return { promise, resolve, reject };
}

function withTimeout(promise, ms, what) {
  let t;
  return Promise.race([
    promise,
    new Promise((_, rej) => { t = setTimeout(() => rej(new Error(`${what} timed out`)), ms); }),
  ]).finally(() => clearTimeout(t));
}

/**
 * A response stream: status/headers resolve in ``ready``; body chunks go to
 * ``onData``; ``done`` resolves at end of body, rejects on reset/close.
 */
class Stream {
  constructor(maxBytes, onData) {
    this.ready = deferred(); this.done = deferred();
    this.status = 0; this.headers = []; this.ended = false; this.bytes = 0;
    this.maxBytes = maxBytes; this.onData = onData;
  }
  onFrame(fr) {
    if (this.ended) return;
    if (fr.kind === "reset") { this.fail(new Error(`stream reset: ${fr.value.reason}`)); return; }
    let data, end;
    if (fr.kind === "response") {
      if (this.status || fr.value.status < 100 || fr.value.status > 599) { this.fail(new Error("invalid or duplicate response head")); return; }
      this.status = fr.value.status; this.headers = fr.value.headers;
      this.ready.resolve(this);
      data = fr.value.body; end = fr.value.end_body;
    } else if (fr.kind === "body_chunk" && this.status) {
      data = fr.value.data; end = fr.value.end_body;
    } else { this.fail(new Error("response body before head")); return; }
    if (data.length) {
      this.bytes += data.length;
      if (this.bytes > this.maxBytes) { this.fail(new Error("response too large")); return; }
      try { this.onData(data); } catch (e) { this.fail(e); return; }
    }
    if (end) { this.ended = true; this.done.resolve(); }
  }
  fail(err) {
    if (this.ended) return;
    this.ended = true;
    this.ready.reject(err); this.done.reject(err);
  }
}

/**
 * ``connect(url, headers)`` -> Promise<{ send(Uint8Array), close(), onmessage, onclose }>
 * (see ws.js). ``log`` gets short lines without secrets.
 */
export class LinkSession {
  constructor({ url, vmToken, device, connect, log = () => {}, handshakeTimeoutMs = 20_000, onInvokeRefused = () => {} }) {
    this.onInvokeRefused = onInvokeRefused;
    this.url = url; this.vmToken = vmToken; this.device = device; this.connect = connect; this.log = log;
    this.handshakeTimeoutMs = handshakeTimeoutMs;
    this.streams = new Map();
    this.controlId = 0; this.registerId = ""; this.decoder = new MessageDecoder();
    this.closed = false; this.registered = deferred(); this.ended = deferred();
    this.outcome = null; this.sendChain = Promise.resolve(); this.recvChain = Promise.resolve();
    this.stats = { invokesRefused: 0, framesIn: 0, framesOut: 0 };
  }

  get alive() { return !this.closed && this.registeredAt != null; }

  async open() {
    this.ws = await this.connect(this.url, { Authorization: `Bearer ${this.vmToken}` });
    const inbox = [];
    let waiter = null;
    this.ws.onmessage = (data) => {
      if (this.transport) { this._enqueue(data); return; }
      inbox.push(data);
      if (waiter) { const w = waiter; waiter = null; w(); }
    };
    this.ws.onclose = (why) => this._end("closed", new Error(`connection closed${why ? ": " + why : ""}`));
    const next = async () => {
      while (!inbox.length) {
        if (this.closed) throw new Error("connection closed during handshake");
        await new Promise((r) => { waiter = r; this._wakeHandshake = r; });
      }
      return inbox.shift();
    };
    const hs = async () => {
      const ini = new NoiseXXInitiator();
      await ini.initialize();
      this.ws.send(await ini.writeMessage1());
      const m2 = await next();
      if (typeof m2 === "string") throw new Error("Noise handshake got a text frame");
      await ini.readMessage2(m2);
      // The bearer already authenticated us at the upgrade; message 3 carries an empty payload.
      this.ws.send(await ini.writeMessage3());
      const [send, recv] = await ini.split();
      return new NoiseTransport(send, recv);
    };
    try {
      this.transport = await withTimeout(hs(), this.handshakeTimeoutMs, "Noise handshake");
    } catch (e) { this.close(); throw e; }
    for (const m of inbox.splice(0)) this._enqueue(m);
    this.log("noise session established");
    await this._openControl();
    await withTimeout(Promise.race([this.registered.promise, this.ended.promise.then(() => { throw new Error(`session ended: ${this.outcome}`); })]),
      this.handshakeTimeoutMs, "link.register");
    return this;
  }

  // ---- sending (serialized: each encryption takes its nonces in call order) --

  _send(makeFrames) {
    const run = this.sendChain.then(async () => {
      if (this.closed) throw new Error("session closed");
      const frames = await makeFrames();
      for (const f of frames) { this.ws.send(f); this.stats.framesOut++; }
    });
    this.sendChain = run.catch((e) => { this._end("send_failed", e); });
    return run;
  }

  async _openControl() {
    let sid;
    const stream = new Stream(Infinity, (d) => this._onControlData(d));
    await this._send(() => {
      const r = this.transport.httpRequest("POST", CONTROL_PATH, { service: "gadget", endBody: false });
      sid = r.stream_id; this.streams.set(sid, stream);
      return r.frames;
    });
    this.controlId = sid;
    stream.ready.promise.then(() => {
      if (stream.status < 200 || stream.status >= 300) {
        this.log(`control stream refused: HTTP ${stream.status}`);
        this._end(stream.status === 403 ? "forbidden" : "closed", new HttpStreamError(stream.status, CONTROL_PATH));
      }
    }, () => {});
    stream.done.promise.then(() => this._end("closed", new Error("control stream ended by VM")),
      (e) => this._end("closed", e));
    this.registerId = crypto.randomUUID();
    const msg = { type: "req", id: this.registerId, method: "link.register", params: registerParams(this.device) };
    if (encodeMessage(msg).length > MAX_CONTROL_MESSAGE_BYTES) throw new Error("link.register exceeds the VM's control message budget");
    await this.sendControl(msg);
    this.log(`sent link.register as ${this.device.nodeId}`);
  }

  sendControl(message) {
    return this._send(() => this.transport.bodyChunk(this.controlId, encodeMessage(message), { service: "gadget" }));
  }

  _onControlData(data) {
    for (const m of this.decoder.feed(data)) this._handle(m);
  }

  _handle(m) {
    if (m.id === this.registerId && m.method == null) {
      if (m.error || m.ok === false) {
        this.log("link.register rejected");
        this._end("forbidden", new Error("link registration rejected"));
        return;
      }
      if (this.registeredAt == null) { this.registeredAt = Date.now(); this.log("registered with the Muse"); }
      this.registered.resolve();
      return;
    }
    if (m.event === "link.unpaired" || m.event === "node.unpaired") {
      this.log("the Muse removed this device");
      this._end("unpaired", new Error("the Muse removed this device"));
      return;
    }
    if (m.method === "link.invoke") {
      // No commands are offered; refuse every invocation (link_client.py _invoke
      // answers each with link.result, so we do too, with ok:false).
      this.stats.invokesRefused++;
      this.onInvokeRefused();
      this.log("refused a command invocation from the Muse");
      if (m.id) this.sendControl({ method: "link.result", id: m.id, ok: false, error: "this relay offers no commands" }).catch(() => {});
    }
  }

  // ---- receiving -------------------------------------------------------------

  _enqueue(data) {
    if (typeof data === "string") return; // text frames are ignored, as in the SDK
    this.recvChain = this.recvChain.then(async () => {
      if (this.closed) return;
      const fr = await this.transport.decryptFrame(data);
      this.stats.framesIn++;
      if (!fr) return;
      const s = this.streams.get(fr.stream_id);
      if (s) {
        s.onFrame(fr);
        if (s.ended && fr.stream_id !== this.controlId) this.streams.delete(fr.stream_id);
      }
    }).catch((e) => this._end("closed", e));
  }

  _end(outcome, err) {
    if (this.closed) return;
    this.closed = true;
    this.outcome = outcome;
    if (this._wakeHandshake) this._wakeHandshake();
    for (const s of this.streams.values()) s.fail(new Error(`session ended (${outcome})`));
    this.streams.clear();
    this.registered.reject(err || new Error(outcome));
    this.ended.resolve(outcome);
    try { this.ws && this.ws.close(); } catch { /* already closed */ }
    this.log(`session ended: ${outcome}${err ? " (" + (err.message || err).toString().slice(0, 120) + ")" : ""}`);
  }

  close() { this._end("stopped"); }

  // ---- requests --------------------------------------------------------------

  static headers(extra = []) {
    return [...extra, { key: "x-request-id", value: crypto.randomUUID() }, { key: "x-app-id", value: APP_ID }];
  }

  /**
   * Open a request; returns { stream, stream_id }. Bodies over 64 KiB go up
   * in 16 KiB body chunks, as link_client.py _request does.
   */
  async _start(method, path, { body = new Uint8Array(0), headers = [], service = "daemon", maxBytes = MAX_RESPONSE_BYTES, onData } = {}) {
    if (this.closed) throw new Error("Muse session is not connected");
    const stream = new Stream(maxBytes, onData || (() => {}));
    let sid;
    const parts = body.length > MAX_INLINE_REQUEST_BYTES;
    await this._send(() => {
      const r = this.transport.httpRequest(method, path, { body: parts ? new Uint8Array(0) : body, service, headers, endBody: !parts });
      sid = r.stream_id; this.streams.set(sid, stream);
      return r.frames;
    });
    if (parts) {
      for (let off = 0; off < body.length; off += REQUEST_CHUNK_BYTES) {
        const part = body.subarray(off, off + REQUEST_CHUNK_BYTES);
        const last = off + part.length === body.length;
        await this._send(() => this.transport.bodyChunk(sid, part, { service, endBody: last }));
      }
    }
    return { stream, sid, service };
  }

  async reset(sid, service = "daemon", reason = "consumer closed") {
    const s = this.streams.get(sid);
    this.streams.delete(sid);
    if (s && s.ended) return;
    if (s) s.fail(new Error("cancelled"));
    if (this.closed) return;
    await this._send(() => this.transport.reset(sid, { service, reason })).catch(() => {});
  }

  /** Buffered request -> { ok, status, response } like link_client.py request(). */
  async request(method, path, { body, headers, service = "daemon", timeoutMs = 60_000 } = {}) {
    const chunks = [];
    const { stream, sid } = await this._start(method, path, { body, headers, service, onData: (d) => chunks.push(d) });
    try {
      await withTimeout(stream.done.promise, timeoutMs, `${method} ${path}`);
    } catch (e) {
      await this.reset(sid, service, "request ended");
      throw e;
    }
    const raw = concat(...chunks);
    let response = null;
    if (raw.length) {
      try { response = JSON.parse(td.decode(raw)); } catch { response = td.decode(raw).slice(0, 2000); }
    }
    return { ok: stream.status >= 200 && stream.status < 300, status: stream.status, response };
  }

  async _postChat(body) {
    return this.request("POST", CHAT_PATH, {
      body: te.encode(pyJson(body)),
      headers: LinkSession.headers([{ key: "Content-Type", value: "application/json" }]),
    });
  }

  /** link_client.py send_chat */
  sendChat(message, { sessionId = null, outputModality = "text", device = null } = {}) {
    const body = { message, output_modality: outputModality, device_id: this.device.nodeId };
    if (sessionId) body.session_id = sessionId;
    if (device != null) body.device = device;
    return this._postChat(body);
  }

  /** link_client.py send_voice */
  sendVoice(wav, { sessionId = null, message = "", outputModality = null, device = null } = {}) {
    if (!wav.length || wav.length > MAX_VOICE_BYTES) throw new Error("voice note must contain at most 2 MiB of WAV audio");
    const voice = { type: "file", mime_type: "audio/wav", filename: "voice_note.wav", data_base64: b64(wav) };
    const body = { message, device_id: this.device.nodeId, items: [...(message.trim() ? [{ type: "text", text: message }] : []), voice] };
    if (sessionId) body.session_id = sessionId;
    if (outputModality != null) body.output_modality = outputModality;
    if (device != null) body.device = device;
    return this._postChat(body);
  }

  /**
   * link_client.py subscribe_chat: calls onEvent(event) for each NDJSON
   * object with type "event". Resolves { close(), done } once Muse accepted
   * the subscription (2xx); rejects with HttpStreamError otherwise.
   */
  async subscribeChat(sessionId, onEvent, { timeoutMs = 60_000 } = {}) {
    let buffered = new Uint8Array(0);
    const emit = (raw) => {
      const text = td.decode(raw).trim();
      if (!text) return;
      let ev;
      try { ev = JSON.parse(text); } catch { return; }
      if (ev && typeof ev === "object" && ev.type === "event") onEvent(ev);
    };
    const onData = (d) => {
      let start = 0;
      for (let i = 0; i < d.length; i++) {
        if (d[i] === 0x0a) {
          const line = concat(buffered, d.subarray(start, i + 1));
          buffered = new Uint8Array(0);
          start = i + 1;
          if (line.length > MAX_CHAT_EVENT_BYTES) throw new Error("Muse chat event exceeds 256 KiB");
          emit(line);
        }
      }
      buffered = concat(buffered, d.subarray(start));
      if (buffered.length > MAX_CHAT_EVENT_BYTES) throw new Error("Muse chat event exceeds 256 KiB");
    };
    const body = te.encode(pyJson(sessionId ? { session_id: sessionId } : {}));
    const { stream, sid } = await this._start("POST", "/chat/subscribe", {
      body, onData, maxBytes: Infinity,
      headers: LinkSession.headers([{ key: "Content-Type", value: "application/json" }, { key: "Accept", value: "application/x-ndjson" }]),
    });
    try {
      await withTimeout(stream.ready.promise, timeoutMs, "chat subscription");
    } catch (e) { await this.reset(sid); throw e; }
    if (stream.status < 200 || stream.status >= 300) { await this.reset(sid); throw new HttpStreamError(stream.status, "/chat/subscribe"); }
    const done = stream.done.promise.then(() => { if (buffered.length) emit(buffered); });
    done.catch(() => {});
    return { done, close: () => this.reset(sid) };
  }

  /** link_client.py stream_tts, buffered: MP3 bytes for a voice-modality reply. */
  async fetchTts(messageId, { timeoutMs = 60_000 } = {}) {
    const id = encodeURIComponent(messageId);
    for (const prefix of ["/api/voice/tts-stream", "/voice/tts-stream"]) {
      const chunks = [];
      const path = `${prefix}?message_id=${id}`;
      const { stream, sid } = await this._start("GET", path, {
        maxBytes: MAX_TTS_BYTES, onData: (d) => chunks.push(d),
        headers: LinkSession.headers([{ key: "Accept", value: "audio/mpeg" }]),
      });
      try {
        await withTimeout(stream.ready.promise, timeoutMs, "TTS");
        if (stream.status === 404 && prefix === "/api/voice/tts-stream") { await this.reset(sid); continue; }
        if (stream.status < 200 || stream.status >= 300) { await this.reset(sid); throw new HttpStreamError(stream.status, prefix); }
        await withTimeout(stream.done.promise, timeoutMs, "TTS body");
      } catch (e) { await this.reset(sid); throw e; }
      return concat(...chunks);
    }
    throw new HttpStreamError(404, "/voice/tts-stream");
  }
}

export function b64(bytes) {
  let s = "";
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
  return btoa(s);
}
