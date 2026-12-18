// Copyright (c) Meta Platforms, Inc. and affiliates.
// Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
// Modified: ported from the Muse Gadgets SDK to JavaScript for this project (see THIRD_PARTY_NOTICES.md).
// One control session with a Muse VM: a JS port (for the watch) of the parts
// of the Muse Gadgets SDK linux/src/musegadget/link_client.py (Apache-2.0,
// Meta) that a relay needs, via the cloud relay's link.js.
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
// error: Muse gets no control over the watch through it.

import { concat, concatList, utf8Encode, utf8Decode, readU32LE, b64Encode, pyJson, pyJsonB64Parts, EMPTY, toHex } from "./bytes.js";
import { NoiseXXInitiator } from "./noise.js";
import { NoiseTransport } from "./transport.js";
import { uuid4 } from "./random.js";
import { safeError } from "./redact.js";

export const NOISE_PATH = "/v1/noise";
export const CONTROL_PATH = "/api/gadget/control";
export const CHAT_PATH = "/chat/stream";
export const GADGET_ME_PATH = "/api/gadget/me"; // link_client.py GADGET_ME_PATH (also the liveness probe)
export const APP_ID = "musegadget"; // link_client.py APP_ID, sent as x-app-id
const MIN_NOISE_MSG2 = 96;   // noise.js MIN_MSG2_LEN: e (32) + encrypted s (48) + payload tag (16)
const MSG2_JOIN_MS = 1500;   // how long to wait for the rest of a message 2 that came in pieces
// printable ASCII of a short piece (an error text would show here), else ""
const printable = (u8) => { let s = ""; for (const b of u8) s += b >= 32 && b < 127 ? String.fromCharCode(b) : "."; return /[A-Za-z]{4}/.test(s) ? JSON.stringify(s.slice(0, 64)) : ""; };
const MAX_INBOUND_MESSAGE = 4 * 1024 * 1024;
const MAX_CONTROL_MESSAGE_BYTES = 256 * 1024;
const MAX_RESPONSE_BYTES = 1024 * 1024;
const MAX_CHAT_EVENT_BYTES = 256 * 1024;
export const MAX_TTS_BYTES = 8 * 1024 * 1024;
const MAX_INLINE_REQUEST_BYTES = 64 * 1024;
const REQUEST_CHUNK_BYTES = 16 * 1024;
export const MAX_VOICE_BYTES = 2 * 1024 * 1024;

export { pyJson };

export function encodeMessage(obj) {
  const data = utf8Encode(pyJson(obj));
  const out = new Uint8Array(4 + data.length);
  const n = data.length;
  out[0] = n & 255; out[1] = (n >>> 8) & 255; out[2] = (n >>> 16) & 255; out[3] = (n >>> 24) & 255;
  out.set(data, 4);
  return out;
}

export class MessageDecoder {
  constructor() { this.buf = EMPTY; }
  feed(data) {
    this.buf = concat(this.buf, data);
    const out = [];
    while (this.buf.length >= 4) {
      const len = readU32LE(this.buf, 0);
      if (len > MAX_INBOUND_MESSAGE) throw new Error(`inbound message too large: ${len}`);
      if (this.buf.length < 4 + len) break;
      const raw = this.buf.slice(4, 4 + len);
      this.buf = this.buf.slice(4 + len);
      if (!raw.length) continue; // keepalive
      try {
        const m = JSON.parse(utf8Decode(raw));
        if (m && typeof m === "object" && !Array.isArray(m)) out.push(m);
      } catch (e) { /* malformed: dropped, as the SDK does */ }
    }
    return out;
  }
}

// encodeURIComponent leaves exactly A-Za-z0-9 and -_.!~*'() alone, like the SDK's
// quote(vm_id, safe="-_.!~*'()").
// appId (the realtime voice call's "hatch-web"): the VM takes the app identity of every request on the
// connection from the upgrade's app_id and drops a per-request x-app-id (esp32 muse_chat_session.cpp
// open_ws, Kconfig MUSE_REALTIME_VOICE_APP_ID); without it a call is refused.
export function noiseUrl(base, vmId, appId = null) {
  return `${base}${NOISE_PATH}?vm_id=${encodeURIComponent(vmId)}${appId ? "&app_id=" + encodeURIComponent(appId) : ""}`;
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
    platform: "linux", // what the SDK's internet gadget sends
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

export function withTimeout(promise, ms, what) {
  let t;
  return Promise.race([
    promise,
    new Promise((_, rej) => { t = setTimeout(() => rej(new Error(`${what} timed out`)), ms); }),
  ]).finally(() => clearTimeout(t));
}

/**
 * A response stream: status/headers resolve in `ready`; body chunks go to
 * `onData`; `done` resolves at end of body, rejects on reset/close.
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
 * LinkSession({ url, vmToken, device, connect, provider, log, ... })
 *   connect(url, headers) -> Promise<ws>; ws = { send(Uint8Array), close(),
 *     onmessage(Uint8Array|string), onclose(why), maxSendBytes? }
 *   provider: crypto provider (crypto_provider.js)
 *   device: { nodeId, displayName, version, modelId, modelName }
 * timing (filled in by open()): { ws_open_ms, handshake_ms, register_ms }
 * userAgent: optional User-Agent for the WebSocket upgrade (the SDK sends musegadget/<version> ...)
 * openTimeoutMs: cap for the WebSocket open; open({ deadline }) also bounds every stage by the turn deadline
 * register: false opens a voice-only session (linux LinkSession(register_device=False), the esp32 voice
 *   session): no control stream and no link.register; it is alive from the end of the handshake
 * appId: the x-app-id header value (default APP_ID); the VM itself goes by the upgrade URL's app_id
 */
export class LinkSession {
  constructor({ url, vmToken, device, connect, provider, log = () => {}, handshakeTimeoutMs = 20000, openTimeoutMs = 20000, userAgent = null, onInvokeRefused = () => {}, noiseKeys = null, register = true, appId = null }) {
    this.onInvokeRefused = onInvokeRefused;
    this.url = url; this.vmToken = vmToken; this.device = device; this.connect = connect; this.log = log;
    this.provider = provider; this.noiseKeys = noiseKeys;
    this.handshakeTimeoutMs = handshakeTimeoutMs; this.openTimeoutMs = openTimeoutMs; this.userAgent = userAgent;
    this.lastRxAt = 0;
    this.lastTxAt = 0; // 9.1.25: when we last sent anything (the keepalive goes 15 s after it)
    this.streams = new Map();
    this.controlId = 0; this.registerId = ""; this.decoder = new MessageDecoder();
    this.closed = false; this.registered = deferred(); this.ended = deferred();
    this.outcome = null;
    this.stats = { invokesRefused: 0, framesIn: 0, framesOut: 0, bytesIn: 0, bytesOut: 0, keepalives: 0 };
    this.timing = {};
    this.inlineMax = MAX_INLINE_REQUEST_BYTES; this.chunkBytes = REQUEST_CHUNK_BYTES;
    this.registeredAt = null;
    this.registerDevice = register !== false; this.appId = appId || APP_ID; this.openedAt = null;
  }

  get alive() { return !this.closed && (this.registeredAt != null || (!this.registerDevice && this.openedAt != null)); }

  /** When the VM was last heard from (ms epoch): the newest decrypted frame, the registration or (no register) the open. */
  get lastActivityAt() { return Math.max(this.lastRxAt || 0, this.registeredAt || 0, this.openedAt || 0); }

  /**
   * open({ deadline, pinRemoteStatic }): WebSocket, Noise XX, link.register. With pinRemoteStatic
   * (hex), a responder whose static key differs is refused right after message 2. Each stage is bounded by its own cap
   * and by `deadline` (ms epoch, default none), so a turn never waits longer than its budget.
   */
  async open({ deadline = Infinity, pinRemoteStatic = null } = {}) {
    const left = (cap, what) => {
      const l = deadline - Date.now();
      if (l <= 0) throw new Error(`turn deadline reached before ${what}`);
      return Math.min(cap, l);
    };
    const t0 = Date.now();
    const headers = { Authorization: `Bearer ${this.vmToken}` };
    if (this.userAgent) headers["User-Agent"] = this.userAgent;
    let pending = null;
    try {
      pending = this.connect(this.url, headers);
      this.ws = await withTimeout(pending, left(this.openTimeoutMs, "the WebSocket opened"), "websocket open");
    } catch (e) {
      // A socket that opens after we gave up is closed at once.
      if (pending) pending.then((late) => { try { if (late && late !== this.ws) late.close(); } catch (x) { /* gone */ } }, () => {});
      this.close();
      throw e;
    }
    if (this.closed) { try { this.ws.close(); } catch (x) { /* gone */ } throw new Error("session closed while connecting"); }
    this.timing.ws_open_ms = Date.now() - t0;
    // A transport that can only carry small messages (the MAS link) lowers the request sizes.
    if (this.ws.maxSendBytes) {
      const room = Math.max(1024, this.ws.maxSendBytes - 512);
      this.inlineMax = Math.min(MAX_INLINE_REQUEST_BYTES, room);
      this.chunkBytes = Math.min(REQUEST_CHUNK_BYTES, room);
    }
    const inbox = [];
    let waiter = null;
    this.ws.onmessage = (data) => {
      if (this.transport) { this._receive(data); return; }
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
    // the next message if one comes within ms, else null
    const nextWithin = async (ms) => {
      if (inbox.length) return inbox.shift();
      if (this.closed || ms <= 0) return null;
      let timer = null;
      await new Promise((r) => { waiter = r; this._wakeHandshake = r; timer = setTimeout(r, ms); });
      clearTimeout(timer);
      if (waiter) waiter = null;
      return inbox.length ? inbox.shift() : null;
    };
    // Message 2 as one byte string. On the watch the phone relays the WebSocket (WearPro/MAS); on
    // 2026-12-13 message 2 arrived as 32 bytes (Noise needs >= 96), so a message split into pieces
    // is joined here, and the piece sizes are logged (sizes and the first bytes of a short piece:
    // an ephemeral public key or an error text, nothing secret).
    const readMsg2 = async (m1) => {
      let m2 = await next();
      if (typeof m2 === "string") throw new Error("Noise handshake got a text frame: " + m2.slice(0, 80));
      if (m2.length >= MIN_NOISE_MSG2) { this.log(`noise msg2: ${m2.length} bytes in 1 piece`); return m2; }
      const sizes = [m2.length];
      this.log(`noise msg2 short piece: ${m2.length} bytes ${toHex(m2.subarray(0, 32))} ${printable(m2)}`);
      if (m1 && m2.length === m1.length && toHex(m2) === toHex(m1)) this.log("noise msg2 piece is our own msg1 (loopback)");
      const until = Date.now() + MSG2_JOIN_MS;
      while (m2.length < MIN_NOISE_MSG2) {
        const more = await nextWithin(until - Date.now());
        if (more == null) break;
        if (typeof more === "string") { this.log(`noise msg2 then a text frame: ${more.slice(0, 80)}`); break; }
        sizes.push(more.length);
        m2 = concat(m2, more);
      }
      this.log(`noise msg2 pieces ${JSON.stringify(sizes)} -> ${m2.length} bytes`);
      return m2;
    };
    const hs = async () => {
      const ini = new NoiseXXInitiator(this.provider, this.noiseKeys || {});
      const m1 = await ini.writeMessage1();
      this._raw(m1);
      // Make our static key while message 2 is on its way, not in the responder's msg2 -> msg3 window.
      const sp = ini.prepareStatic();
      sp.catch(() => {});
      // msg1 is our ephemeral PUBLIC key (not secret): logged so a 32-byte "msg2" can be compared with it
      // (2026-12-13: the Mac relay saw nothing from the watch, yet the watch got 32 bytes back).
      this.log(`noise msg1 sent: ${m1.length} bytes ${toHex(m1.subarray(0, 32))}`);
      const m2 = await readMsg2(m1);
      await sp;
      await ini.readMessage2(m2);
      // A pinned responder key is checked before message 3 (our static key) and link.register go out.
      if (pinRemoteStatic && toHex(ini.remoteStatic || EMPTY) !== String(pinRemoteStatic).toLowerCase()) {
        throw new Error("the VM's Noise static key does not match the pinned key");
      }
      // The bearer already authenticated us at the upgrade; message 3 carries an empty payload.
      this._raw(await ini.writeMessage3());
      this.remoteStatic = ini.remoteStatic;
      const [send, recv] = ini.split();
      return new NoiseTransport(send, recv, { rng: this.provider });
    };
    const th = Date.now();
    try {
      this.transport = await withTimeout(hs(), left(this.handshakeTimeoutMs, "the Noise handshake"), "Noise handshake");
    } catch (e) { this.close(); throw e; }
    this.timing.handshake_ms = Date.now() - th;
    for (const m of inbox.splice(0)) this._receive(m);
    this.log("noise session established");
    if (!this.registerDevice) { this.openedAt = Date.now(); return this; }   // voice-only: no control stream
    const tr = Date.now();
    try {
      const budget = left(this.handshakeTimeoutMs, "link.register");
      this._openControl();
      await withTimeout(Promise.race([this.registered.promise, this.ended.promise.then(() => { throw new Error(`session ended: ${this.outcome}`); })]),
        budget, "link.register");
    } catch (e) { this.close(); throw e; }
    this.timing.register_ms = Date.now() - tr;
    return this;
  }

  // ---- sending (synchronous: each encryption takes its nonces in call order) --

  _raw(bytes) {
    if (this.closed) throw new Error("session closed");
    this.ws.send(bytes);
    this.stats.bytesOut += bytes.length;
    this.lastTxAt = Date.now();
  }

  /** Encrypt and send now; failures end the session. Returns a resolved/rejected promise. */
  _send(makeFrames, quiet = false) {
    try {
      if (this.closed) throw new Error("session closed");
      const frames = makeFrames();
      for (const f of frames) { this.ws.send(f); this.stats.framesOut++; this.stats.bytesOut += f.length; }
      this.lastTxAt = Date.now();
      return Promise.resolve();
    } catch (e) {
      if (!quiet) this._end("send_failed", e);
      return Promise.reject(e);
    }
  }

  _openControl() {
    let sid;
    const stream = new Stream(Infinity, (d) => this._onControlData(d));
    this._send(() => {
      const r = this.transport.httpRequest("POST", CONTROL_PATH, { service: "gadget", endBody: false });
      sid = r.stream_id; this.streams.set(sid, stream);
      return r.frames;
    }).catch(() => {});
    this.controlId = sid;
    stream.ready.promise.then(() => {
      if (stream.status < 200 || stream.status >= 300) {
        this.log(`control stream refused: HTTP ${stream.status}`);
        this._end(stream.status === 403 ? "forbidden" : "closed", new HttpStreamError(stream.status, CONTROL_PATH));
      }
    }, () => {});
    stream.done.promise.then(() => this._end("closed", new Error("control stream ended by VM")),
      (e) => this._end("closed", e));
    this.registerId = uuid4(this.provider);
    const msg = { type: "req", id: this.registerId, method: "link.register", params: registerParams(this.device) };
    if (encodeMessage(msg).length > MAX_CONTROL_MESSAGE_BYTES) throw new Error("link.register exceeds the VM's control message budget");
    this.sendControl(msg).catch(() => {});
    this.log(`sent link.register as ${this.device.nodeId}`);
  }

  /**
   * 9.1.25: the SDK's keepalive (zephyr/src/mg_vm_link.c send_keepalive, esp32 noise_control.cpp
   * ble_keepalive): an empty BodyChunk (end_body false) on the open control stream. No new POST. Our
   * control stream is POST /api/gadget/control on the gadget service (as link_client.py), so the chunk
   * goes there: 38 bytes on the wire. A failed send ends the session, as the SDK's does. -> true if sent.
   */
  keepalive() {
    if (!this.alive || !this.controlId || !this.transport) return false;
    this._send(() => this.transport.bodyChunk(this.controlId, EMPTY, { service: "gadget" })).catch(() => {});
    if (this.closed) return false; // _send ended the session synchronously
    this.stats.keepalives++;
    return true;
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

  _receive(data) {
    if (typeof data === "string" || this.closed) return; // text frames are ignored, as in the SDK
    let fr;
    try {
      this.stats.bytesIn += data.length;
      fr = this.transport.decryptFrame(data);
      this.stats.framesIn++;
      this.lastRxAt = Date.now();
      // progress every 25 frames (G12 2026-12-13: the watch app stopped while the reply was coming in)
      if (this.stats.framesIn % 25 === 0) this.log(`rx ${this.stats.framesIn} frames, ${this.stats.bytesIn} bytes`);
    } catch (e) {
      this.log(`frame ${this.stats.framesIn + 1} (${data.length} bytes) did not decrypt: ${safeError(e).slice(0, 80)}`);
      this._end("closed", e); return;
    }
    if (!fr) return;
    const s = this.streams.get(fr.stream_id);
    if (s) {
      s.onFrame(fr);
      if (s.ended && fr.stream_id !== this.controlId) this.streams.delete(fr.stream_id);
    }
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
    try { if (this.ws) this.ws.close(); } catch (e) { /* already closed */ }
    this.log(`session ended: ${outcome}${err ? " (" + safeError(err).slice(0, 120) + ")" : ""}`);
  }

  close() { this._end("stopped"); }

  // ---- requests --------------------------------------------------------------

  headers(extra = []) {
    return [...extra, { key: "x-request-id", value: uuid4(this.provider) }, { key: "x-app-id", value: this.appId }];
  }

  /**
   * Open a request; returns { stream, sid }. Bodies over inlineMax (64 KiB by
   * default, less on the MAS link) go up in chunkBytes body chunks, as
   * link_client.py _request does.
   */
  async _start(method, path, { body = EMPTY, headers = [], service = "daemon", maxBytes = MAX_RESPONSE_BYTES, onData } = {}) {
    if (this.closed) throw new Error("Muse session is not connected");
    const stream = new Stream(maxBytes, onData || (() => {}));
    let sid;
    // body is bytes, or a piece source { length, next() } (pyJsonB64Parts) that always goes up in chunks
    const source = typeof body.next === "function";
    const parts = source || body.length > this.inlineMax;
    await this._send(() => {
      const r = this.transport.httpRequest(method, path, { body: parts ? EMPTY : body, service, headers, endBody: !parts });
      sid = r.stream_id; this.streams.set(sid, stream);
      return r.frames;
    });
    if (parts) {
      const total = body.length;
      for (let off = 0; off < total;) {
        let part = source ? body.next() : body.subarray(off, off + this.chunkBytes);
        if (!part || !part.length) throw new Error("request body ended early");
        off += part.length;
        const last = off >= total;
        await this._send(() => this.transport.bodyChunk(sid, part, { service, endBody: last }));
        part = null;
        // Let inbound events and the UI run between large chunks.
        await new Promise((r) => setTimeout(r, 0));
      }
    }
    return { stream, sid, service };
  }

  /**
   * A long-lived request whose body stays open (the realtime voice call's media stream, esp32
   * muse_session_call_open(media=true)): `body` goes in the request frame with end_body false, as the
   * esp32 client sends its admission record. The response has no size cap (maxBytes Infinity) unless one
   * is given; body chunks go to onData as they come.
   *   -> { stream, sid, service, send(bytes) (split at chunkBytes), halfClose(), reset(reason) }
   * send/halfClose are synchronous (each encryption takes its nonces in call order) and return promises.
   */
  async openDuplex(method, path, { body = EMPTY, headers = [], service = "daemon", maxBytes = Infinity, onData } = {}) {
    if (this.closed) throw new Error("Muse session is not connected");
    if (body.length > this.inlineMax) throw new Error("the first body of a duplex request must fit in one message");
    const stream = new Stream(maxBytes, onData || (() => {}));
    let sid;
    await this._send(() => {
      const r = this.transport.httpRequest(method, path, { body, service, headers, endBody: false });
      sid = r.stream_id; this.streams.set(sid, stream);
      return r.frames;
    });
    const send = (data) => this._send(() => {
      let frames = [];
      for (let off = 0; off < data.length; off += this.chunkBytes) {
        frames = frames.concat(this.transport.bodyChunk(sid, data.subarray(off, off + this.chunkBytes), { service, endBody: false }));
      }
      return frames;
    });
    const halfClose = () => this._send(() => this.transport.bodyChunk(sid, EMPTY, { service, endBody: true }));
    return { stream, sid, service, send, halfClose, reset: (reason = "call ended") => this.reset(sid, service, reason) };
  }

  async reset(sid, service = "daemon", reason = "consumer closed") {
    const s = this.streams.get(sid);
    this.streams.delete(sid);
    if (s && s.ended) return;
    if (s) s.fail(new Error("cancelled"));
    if (this.closed) return;
    await this._send(() => this.transport.reset(sid, { service, reason })).catch(() => {});
  }

  /**
   * Liveness probe for a session that has been idle: GET /api/gadget/me on the gadget service (the
   * SDK reads it once per session). Any response head proves the VM still hears us; resolves with
   * the HTTP status, rejects on timeout or a dead session. Used instead of the SDK's WebSocket ping,
   * which neither @system.websocketfactory nor gxws exposes to JS.
   */
  async probe(timeoutMs = 5000) {
    const { stream, sid } = await this._start("GET", GADGET_ME_PATH, { service: "gadget", headers: this.headers() });
    try {
      await withTimeout(stream.ready.promise, timeoutMs, "liveness probe");
    } catch (e) { await this.reset(sid, "gadget", "probe ended"); throw e; }
    if (!stream.ended) await this.reset(sid, "gadget", "probe done");
    else this.streams.delete(sid);
    return stream.status;
  }

  /** Buffered request -> { ok, status, response } like link_client.py request(). */
  async request(method, path, { body, headers, service = "daemon", timeoutMs = 60000 } = {}) {
    const chunks = [];
    const { stream, sid } = await this._start(method, path, { body, headers, service, onData: (d) => chunks.push(d) });
    try {
      await withTimeout(stream.done.promise, timeoutMs, `${method} ${path}`);
    } catch (e) {
      await this.reset(sid, service, "request ended");
      throw e;
    }
    const raw = concatList(chunks);
    let response = null;
    if (raw.length) {
      const text = utf8Decode(raw);
      try { response = JSON.parse(text); } catch (e) { response = text.slice(0, 2000); }
    }
    return { ok: stream.status >= 200 && stream.status < 300, status: stream.status, response };
  }

  _postChat(body) {
    return this.request("POST", CHAT_PATH, {
      body: utf8Encode(pyJson(body)),
      headers: this.headers([{ key: "Content-Type", value: "application/json" }]),
    });
  }

  /** link_client.py send_chat */
  sendChat(message, { sessionId = null, outputModality = "text", device = null } = {}) {
    const body = { message, output_modality: outputModality, device_id: this.device.nodeId };
    if (sessionId) body.session_id = sessionId;
    if (device != null) body.device = device;
    return this._postChat(body);
  }

  /** link_client.py send_voice (wav: Uint8Array RIFF/WAVE, at most 2 MiB) */
  sendVoice(wav, { sessionId = null, message = "", outputModality = null, device = null } = {}) {
    if (!wav.length || wav.length > MAX_VOICE_BYTES) throw new Error("voice note must contain at most 2 MiB of WAV audio");
    // the body is made one chunk at a time (pyJsonB64Parts): same JSON bytes as before, and only one
    // chunk of it is ever on the heap next to the WAV
    const MARK = "\u0000museDirect-voice\u0000";
    const voice = { type: "file", mime_type: "audio/wav", filename: "voice_note.wav", data_base64: MARK };
    const body = { message, device_id: this.device.nodeId, items: [...(message.trim() ? [{ type: "text", text: message }] : []), voice] };
    if (sessionId) body.session_id = sessionId;
    if (outputModality != null) body.output_modality = outputModality;
    if (device != null) body.device = device;
    return this.request("POST", CHAT_PATH, {
      body: pyJsonB64Parts(body, MARK, wav, this.chunkBytes),
      headers: this.headers([{ key: "Content-Type", value: "application/json" }]),
    });
  }

  /**
   * link_client.py subscribe_chat: calls onEvent(event) for each NDJSON object
   * with type "event". Resolves { close(), done } once Muse accepted the
   * subscription (2xx); rejects with HttpStreamError otherwise.
   */
  async subscribeChat(sessionId, onEvent, { timeoutMs = 60000 } = {}) {
    let buffered = EMPTY;
    const emit = (raw) => {
      const text = utf8Decode(raw).trim();
      if (!text) return;
      let ev;
      try { ev = JSON.parse(text); } catch (e) { return; }
      if (ev && typeof ev === "object" && ev.type === "event") onEvent(ev);
    };
    const onData = (d) => {
      let start = 0;
      for (let i = 0; i < d.length; i++) {
        if (d[i] === 0x0a) {
          const line = concat(buffered, d.subarray(start, i + 1));
          buffered = EMPTY;
          start = i + 1;
          if (line.length > MAX_CHAT_EVENT_BYTES) throw new Error("Muse chat event exceeds 256 KiB");
          emit(line);
        }
      }
      buffered = concat(buffered, d.subarray(start));
      if (buffered.length > MAX_CHAT_EVENT_BYTES) throw new Error("Muse chat event exceeds 256 KiB");
    };
    const body = utf8Encode(pyJson(sessionId ? { session_id: sessionId } : {}));
    const { stream, sid } = await this._start("POST", "/chat/subscribe", {
      body, onData, maxBytes: Infinity,
      headers: this.headers([{ key: "Content-Type", value: "application/json" }, { key: "Accept", value: "application/x-ndjson" }]),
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
  async fetchTts(messageId, { timeoutMs = 60000, maxBytes = MAX_TTS_BYTES, onChunk = null } = {}) {
    const id = encodeURIComponent(messageId);
    for (const prefix of ["/api/voice/tts-stream", "/voice/tts-stream"]) {
      const chunks = [];
      const path = `${prefix}?message_id=${id}`;
      const { stream, sid } = await this._start("GET", path, {
        maxBytes, onData: (d) => { chunks.push(d); if (onChunk) { try { onChunk(d); } catch (e) { /* the caller's problem */ } } },
        headers: this.headers([{ key: "Accept", value: "audio/mpeg" }]),
      });
      try {
        await withTimeout(stream.ready.promise, timeoutMs, "TTS");
        if (stream.status === 404 && prefix === "/api/voice/tts-stream") { await this.reset(sid); continue; }
        if (stream.status < 200 || stream.status >= 300) { await this.reset(sid); throw new HttpStreamError(stream.status, prefix); }
        await withTimeout(stream.done.promise, timeoutMs, "TTS body");
      } catch (e) { await this.reset(sid); throw e; }
      return concatList(chunks);
    }
    throw new HttpStreamError(404, "/voice/tts-stream");
  }
}
