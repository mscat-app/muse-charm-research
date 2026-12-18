// In-process fake Muse backend for loopback tests (Node and QuickJS): the same
// behaviour as test/e2e/fake_muse.py (which uses the SDK's own Python code),
// re-expressed in JS on the watch modules, plus mocks of the three watch
// transports: @system.fetch, @system.websocketfactory and the gxws binding.
// Plain ES module, no Node APIs, so tools/bundle.mjs can bundle it for QuickJS.

import { NoiseXXResponder } from "../../src/noise.js";
import { encodeServiceFrame, encodeServiceResponse, decodeServiceRequest, decodeServiceFrame } from "../../src/envelope.js";
import { encodeNoiseFrames, NoiseFrameDecoder, randomChunkId } from "../../src/framing.js";
import { encodeMessage, MessageDecoder } from "../../src/link.js";
import { utf8Encode, utf8Decode, EMPTY, toU8, b64Encode, b64Decode } from "../../src/bytes.js";

export const VM_ID = "vm-test-1";
export const REPLY_TEXT = "今日は晴れです。傘はいりません。";
// the realtime voice call (/voice/realtime): what the fake Muse says back, and what it heard
export const CALL_REPLY_TEXT = "はい、聞こえています。";
export const CALL_HEARD_TEXT = "聞こえますか";
export const CALL_SESSION_ID = "sess-fake-1";
export const CALL_THREAD_ID = "thr-fake-1";

/** 24 kHz PCM16LE mono: a 440 Hz tone (amplitude amp) of n samples, starting at sample `from`. */
export function tone24k(n, from = 0, amp = 8000) {
  const out = new Uint8Array(n * 2);
  for (let i = 0; i < n; i++) { const v = Math.round(amp * Math.sin(2 * Math.PI * 440 * (from + i) / 24000)); out[2 * i] = v & 255; out[2 * i + 1] = (v >> 8) & 255; }
  return out;
}

const later = (f, ms = 0) => setTimeout(f, ms);

export class FakeMuse {
  constructor(provider, { mp3 = new Uint8Array(0), scenario = "normal" } = {}) {
    this.p = provider;
    this.state = { access_token: "", refresh_token: "", node_id: "", vm_token: "", tts_mp3: mp3, scenario, wakeStatus: 403,
      // /voice/realtime: callMode "accept" | "refuse" (HTTP 403) | "error" (an error event before live) |
      // "mismatch" (readiness for another call id) | "silent" (never live); callReplyMs of 24 kHz reply audio
      // (100 ms deltas); callQuietFrames: silent appends after speech that end the user's turn;
      // callEndAnswer / callEndStatus: the end-call's answer. asleep: false | "all" | "call" (upgrades with
      // app_id only): the upgrade fails with asleepCode (13: "Permission denied", as WearPro says; or 502)
      callMode: "accept", callReplyMs: 2000, callQuietFrames: 3, callEndAnswer: { ok: true, result: { ok: true } }, callEndStatus: 200,
      asleep: false, asleepCode: 13 };
    this.log = { fetch_vms: [], refresh: [], upgrades: [], gadget_me: [], handshakes: 0, register: [], chat: [], subscribe: [], tts: [], link_result: [], resets: 0, errors: [], keepalives: [], wake: [], requests: [], calls: [], endCalls: [] };
    this.tokenSeq = 0;
  }

  // ---- @system.fetch mock (non-2xx rejects with {code, message}, like Glyphix) ----
  fetchModule() {
    const self = this;
    return {
      fetch(opts) {
        return new Promise((resolve, reject) => later(() => {
          const r = self.http(opts);
          if (r.code >= 200 && r.code < 300) resolve({ code: r.code, headers: { "Content-Type": "application/json" }, data: JSON.stringify(r.body) });
          else reject({ code: r.code, message: "Error" + JSON.stringify(r.body) + "\u0000" });
        }));
      },
    };
  }

  http({ url, method = "GET", header = {}, data }) {
    const path = url.replace(/^[a-z]+:\/\/[^/]+/, "").split("?")[0];
    const auth = header.Authorization || "";
    const s = this.state;
    if (path === "/fetch_vms" && method === "GET") {
      const ok = auth === `Bearer ${s.access_token}`;
      this.log.fetch_vms.push({ ok, api_version: header["X-API-Version"] });
      if (!ok) return { code: 401, body: { error: "unauthorized" } };
      if (s.noVms) return { code: 200, body: { vm_list: [] } };   // 9.1.25 review 2: an account with no VM
      return { code: 200, body: { vm_list: [
        { vm_ws_url: "wss://ignored.example/v1/noise", vm_auth_token: s.vm_token, vm_name: "Test VM", vm_id: VM_ID, default: true },
        { vm_url: "wss://other.example", vm_auth_token: "other", vm_name: "Other", vm_id: "vm-other" },
      ] } };
    }
    if (path === "/device_token/refresh" && method === "POST") {
      let req = {};
      try { req = JSON.parse(data); } catch (e) { req = {}; }
      const raw = s.refresh_token.split(":").pop();
      const ok = auth === `Bearer hatch_refresh:${raw}` && req.device_id === s.node_id;
      this.log.refresh.push({ ok, device_id: req.device_id, has_sdk_token: "sdk_token" in req, presented_access_token: !!s.access_token && auth.indexOf(s.access_token) >= 0 });
      if (!ok) return { code: 401, body: { error: "bad refresh token" } };
      this.tokenSeq++;
      s.access_token = "acc-rot-" + this.tokenSeq;
      s.refresh_token = "hatch_refresh:ref-rot-" + this.tokenSeq;
      return { code: 200, body: { payload: { access_token: s.access_token, refresh_token: s.refresh_token } } };
    }
    if (path === "/vm/wake" && method === "POST") { // 9.1.25: commit 7817857; the real server says 401/403 to device tokens today
      let req = null;
      try { req = JSON.parse(data); } catch (e) { req = null; }
      this.log.wake.push({ auth_ok: auth === `Bearer ${s.access_token}`, body: req, api_version: header["X-API-Version"], content_type: header["Content-Type"], user_agent: header["User-Agent"] || null, at: Date.now() });
      const code = s.wakeStatus;
      return { code, body: code >= 200 && code < 300 ? { ok: true } : { error: "Forbidden" } };
    }
    return { code: 404, body: { error: "not found" } };
  }

  // ---- a server-side connection; toClient(bytes) delivers to the client adapter ----
  accept(url, headers, toClient, closeClient) {
    const q = url.split("?")[1] || "";
    const vm = decodeURIComponent((q.match(/vm_id=([^&]*)/) || [])[1] || "");
    const appId = (q.match(/(?:^|&)app_id=([^&]*)/) || [])[1];
    const auth = headers.Authorization || headers.authorization || "";
    const authOk = auth === `Bearer ${this.state.vm_token}`;
    this.log.upgrades.push({ path: url.replace(/^[a-z]+:\/\/[^/]+/, "").split("?")[0], vm_id: vm, app_id: appId === undefined ? null : decodeURIComponent(appId), auth_ok: authOk, user_agent: headers["User-Agent"] || headers["user-agent"] || null });
    const s = this.state;
    if (s.asleep === "all" || (s.asleep === "call" && appId !== undefined)) return { status: s.asleepCode, reason: s.asleepCode === 13 ? "Permission denied" : "upgrade rejected" };
    if (!authOk) return { status: 401 };
    if (vm !== VM_ID) return { status: 403 };
    const conn = new VmConn(this, toClient, closeClient);
    (this.conns || (this.conns = [])).push(conn); // 9.1.25 tests: drop one from the server side
    return { status: 101, conn };
  }

  // ---- mock @system.websocketfactory (as observed in glyphix-emu) ----
  websocketFactory() {
    const self = this;
    return {
      create({ url, header }) {
        const ws = { onopen: null, onmessage: null, onclose: null, onerror: null };
        let conn = null, closed = false;
        later(() => {
          const r = self.accept(url, header || {}, (bytes) => later(() => {
            if (closed || !ws.onmessage) return;
            const sab = new SharedArrayBuffer(bytes.length); new Uint8Array(sab).set(bytes);
            ws.onmessage({ data: sab, isBinary: true });
          }), () => later(() => { if (!closed) { closed = true; if (ws.onclose) ws.onclose({ code: 1000, reason: "" }); } }));
          if (r.status !== 101) { if (ws.onerror) ws.onerror({ code: r.status, reason: r.reason || "upgrade rejected" }); return; }
          conn = r.conn;
          if (ws.onopen) ws.onopen();
        }, 1);
        ws.send = ({ data }) => {
          if (!(data instanceof ArrayBuffer)) return; // the emulator drops typed arrays silently
          const copy = new Uint8Array(data).slice();
          later(() => { if (conn && !closed) conn.onClient(copy); });
        };
        ws.close = ({ code = 1000, reason = "" } = {}) => {
          later(() => { if (!closed) { closed = true; if (conn) conn.closed = true; if (ws.onclose) ws.onclose({ code, reason }); } });
        };
        return ws;
      },
    };
  }

  // ---- mock gxws binding (inwatch/fwpatch/src/gxws.c semantics) ----
  // opts.sendOpen: push event 0 after a successful upgrade (inferred on the watch)
  // opts.queueCap: native queue limit in events (64 on the watch)
  // opts.splitFirst: deliver the first server message (Noise message 2) in pieces of this many bytes,
  // as the phone relay may do (watch 2026-12-13: message 2 arrived as 32 bytes)
  gxwsModule({ sendOpen = true, queueCap = 64, queueBytes = 200 * 1024, splitFirst = 0 } = {}) {
    const self = this;
    const socks = new Map();
    let next = 0x2000;
    const push = (s, ev) => {
      const len = ev.data ? (typeof ev.data === "string" ? ev.data.length : ev.data.byteLength) : 0;
      if (s.q.length >= queueCap || s.bytes + len > queueBytes) { s.dropped++; return; }
      s.q.push(ev); s.bytes += len;
    };
    return {
      version: "gxws-0.1",
      calls: { open: 0, send: 0, close: 0, poll: 0, free: 0, headerLines: [] },
      open(url, headerLines, maxMsg) {
        this.calls.open++; this.calls.headerLines.push(headerLines);
        const headers = {};
        for (const line of String(headerLines).split("\r\n")) { const i = line.indexOf(":"); if (i > 0) headers[line.slice(0, i)] = line.slice(i + 1); }
        const h = next += 8;
        const s = { q: [], bytes: 0, dropped: 0, conn: null, closed: false, maxMsg };
        socks.set(h, s);
        const r = self.accept(url, headers, (bytes) => later(() => {
          if (s.closed) return;
          if (splitFirst && !s.splitDone) {
            s.splitDone = true;
            for (let i = 0; i < bytes.length; i += splitFirst) push(s, { event: 1, code: 0, opcode: 2, data: bytes.slice(i, i + splitFirst).buffer });
            return;
          }
          push(s, { event: 1, code: 0, opcode: 2, data: bytes.slice().buffer });
        }),
          () => later(() => { if (!s.closed) { s.closed = true; push(s, { event: 2, code: 1000, opcode: 1, data: "" }); } }));
        if (r.status !== 101) { push(s, { event: 3, code: 500, opcode: 1, data: `upgrade failed: HTTP ${r.status}` }); return h; }
        s.conn = r.conn;
        if (sendOpen) later(() => push(s, { event: 0, code: 200, opcode: 1, data: "" }), 2); // the watch reports code 200 (HTTP status) with open (G11 stage 5)
        return h;
      },
      send(h, data, opcode) {
        this.calls.send++;
        const s = socks.get(h);
        if (!s || s.closed || !s.conn) return -1;
        if (!(data instanceof ArrayBuffer)) return -1;
        const copy = new Uint8Array(data).slice();
        // like WearPro (G12 2026-12-13): the phone's opcode 2 is a PING; the server's pong comes back as event 4
        if (opcode === 2) { later(() => { if (!s.closed) push(s, { event: 4, code: 200, opcode: 10, data: copy.slice().buffer }); }); return copy.length; }
        if (opcode !== 1) return -1;
        later(() => s.conn.onClient(copy));
        return 0;
      },
      close(h, code = 1000) {
        this.calls.close++;
        const s = socks.get(h);
        if (!s) return -1;
        if (!s.closed) { s.closed = true; if (s.conn) s.conn.closed = true; push(s, { event: 2, code: 1000, opcode: 1, data: "" }); }
        return 0;
      },
      poll(h) {
        this.calls.poll++;
        const s = socks.get(h);
        if (!s || !s.q.length) return undefined;
        const ev = s.q.shift();
        s.bytes -= ev.data ? (typeof ev.data === "string" ? ev.data.length : ev.data.byteLength) : 0;
        return Object.assign({ dropped: s.dropped }, ev);
      },
      pending(h) { const s = socks.get(h); return s ? s.q.length : -1; },
      free(h) { this.calls.free++; socks.delete(h); return 0; },
      _socks: socks,
    };
  }
}

/** One /v1/noise connection: Noise responder, then a tiny VM daemon (fake_muse.py Vm). */
class VmConn {
  constructor(muse, toClient, closeClient) {
    this.m = muse; this.p = muse.p; this.toClient = toClient; this.closeClient = closeClient;
    this.decoder = new NoiseFrameDecoder();
    this.messages = new MessageDecoder();
    this.controlId = null; this.subscribers = new Map(); this.uploads = new Map();
    this.turnNo = 0; this.doneReplies = new Set(); this.calls = new Map();
    this.phase = 0; this.closed = false;
    this.responder = new NoiseXXResponder(this.p);
    this.inbox = Promise.resolve();
  }

  onClient(bytes) {
    // strictly sequential, like the asyncio server
    this.inbox = this.inbox.then(() => this._onClient(bytes)).catch((e) => { this.m.log.errors.push("vm: " + (e && e.message)); });
  }

  async _onClient(bytes) {
    if (this.closed) return;
    if (this.phase === 0) { this.toClient(await this.responder.readMessage1WriteMessage2(bytes)); this.phase = 1; return; }
    if (this.phase === 1) {
      await this.responder.readMessage3(bytes);
      [this.send, this.recv] = this.responder.split();
      this.phase = 2; this.m.log.handshakes++;
      return;
    }
    const plain = this.recv.decryptWithAd(EMPTY, bytes);
    const whole = this.decoder.decode(plain);
    if (whole === null) return;
    const req = decodeServiceRequest(whole);
    await this.onFrame(req.service, decodeServiceFrame(req.payload));
  }

  sendFrame(frame) {
    if (this.closed) return;
    for (const chunk of encodeNoiseFrames(encodeServiceResponse(encodeServiceFrame(frame)), randomChunkId(this.p))) {
      this.toClient(this.send.encryptWithAd(EMPTY, chunk));
    }
  }
  respond(sid, status, body = EMPTY, end = true, headers = []) { this.sendFrame({ stream_id: sid, kind: "response", value: { status, headers, body, end_body: end } }); }
  chunk(sid, data, end = false) { this.sendFrame({ stream_id: sid, kind: "body_chunk", value: { data, end_body: end } }); }
  control(message) { this.chunk(this.controlId, encodeMessage(message)); }

  async onFrame(service, fr) {
    const sid = fr.stream_id;
    if (fr.kind === "reset") { this.m.log.resets++; this.subscribers.delete(sid); const c = this.calls.get(sid); if (c) { c.reset = true; this.calls.delete(sid); } return; }
    if (fr.kind === "body_chunk") {
      if (this.calls.has(sid)) { this.callData(this.calls.get(sid), fr.value.data, fr.value.end_body); return; }
      if (sid === this.controlId) {
        if (!fr.value.data.length) this.m.log.keepalives.push({ service, end_body: fr.value.end_body, at: Date.now() }); // 9.1.25: the SDK keepalive
        for (const msg of this.messages.feed(fr.value.data)) this.onControl(msg);
      }
      else if (this.uploads.has(sid)) {
        const u = this.uploads.get(sid);
        u.parts.push(fr.value.data);
        if (fr.value.end_body) {
          this.uploads.delete(sid);
          let n = 0; for (const p of u.parts) n += p.length;
          const body = new Uint8Array(n); let o = 0; for (const p of u.parts) { body.set(p, o); o += p.length; }
          await this.onRequest(service, sid, u.path, "POST", body, u.headers);
        }
      }
      return;
    }
    const req = fr.value;
    this.m.log.requests.push({ verb: req.verb, path: req.path, service });
    if (req.path === "/api/gadget/control") {
      if (service !== 6) throw new Error("control stream must use the gadget service");
      this.controlId = sid;
      this.respond(sid, 200, EMPTY, false);
      return;
    }
    if (req.verb === "POST" && req.path.indexOf("/voice/realtime") === 0) { this.startCall(service, sid, req); return; }
    if (req.verb === "POST" && !req.end_body) { this.uploads.set(sid, { path: req.path, parts: [req.body], headers: req.headers }); return; }
    await this.onRequest(service, sid, req.path, req.verb, req.body, req.headers);
  }

  onControl(msg) {
    if (msg.method === "link.register") { this.m.log.register.push(msg.params); this.control({ type: "res", id: msg.id, ok: true }); }
    else if (msg.method === "link.result") this.m.log.link_result.push(msg);
  }

  async onRequest(service, sid, path, verb, body, headers) {
    const hdr = {};
    for (const h of headers || []) hdr[h.key.toLowerCase()] = h.value;
    if (path === "/chat/subscribe") {
      const req = JSON.parse(utf8Decode(body) || "{}");
      this.m.log.subscribe.push({ body: req, accept: hdr.accept, service });
      this.subscribers.set(sid, req.session_id || null);
      this.respond(sid, 200, EMPTY, false, [{ key: "content-type", value: "application/x-ndjson" }]);
      return;
    }
    if (path === "/chat/stream") {
      const req = JSON.parse(utf8Decode(body));
      this.turnNo++;
      const userId = `u${this.turnNo}-${(Math.random() * 1e6) | 0}`;
      const summary = Object.assign({}, req);
      if (req.items) summary.items = req.items.map((it) => (it.data_base64 ? Object.assign({}, it, { data_base64: it.data_base64.length, data_b64_head: it.data_base64.slice(0, 64), data_b64_tail: it.data_base64.slice(-64), data_b64_full: it.data_base64 }) : it));
      summary.service = service; summary.x_app_id = hdr["x-app-id"]; summary.has_request_id = !!hdr["x-request-id"];
      this.m.log.chat.push(summary);
      this.events([{ type: "event", event: "message.user", payload: { session_id: "main", message_id: userId, role: "user", text: req.message || "" } }]);
      this.respond(sid, 200, utf8Encode(JSON.stringify({ message_id: userId, session_id: "main" })), true, [{ key: "content-type", value: "application/json" }]);
      later(() => this.answer(userId), this.m.state.answerDelayMs || 50);   // 9.1.25 review 2: a slow Muse
      return;
    }
    if (path === "/api/gadget/me" && verb === "GET") { // fake_muse.py answers the same
      this.m.log.gadget_me.push({ service });
      if (this.m.state.meSilent) return;   // 9.1.25 review 2: a probe that gets no answer (the socket stays up)
      this.respond(sid, 200, utf8Encode('{"ok":true,"result":{"muse_name":"Muse"}}'), true, [{ key: "content-type", value: "application/json" }]);
      return;
    }
    if (path === "/voice/end-call" && verb === "POST") {
      let req = null;
      try { req = JSON.parse(utf8Decode(body)); } catch (e) { req = null; }
      this.m.log.endCalls.push({ body: req, content_type: hdr["content-type"], x_app_id: hdr["x-app-id"], service, at: Date.now() });
      const st = this.m.state;
      this.respond(sid, st.callEndStatus, utf8Encode(JSON.stringify(st.callEndAnswer)), true, [{ key: "content-type", value: "application/json" }]);
      return;
    }
    if (path.indexOf("/api/voice/tts-stream") === 0) {
      const mid = decodeURIComponent((path.match(/message_id=([^&]*)/) || [])[1] || "");
      this.m.log.tts.push({ message_id: mid, accept: hdr.accept });
      if (!this.doneReplies.has(mid)) { this.respond(sid, 404); return; }
      const mp3 = this.m.state.tts_mp3;
      this.respond(sid, 200, EMPTY, false, [{ key: "content-type", value: "audio/mpeg" }]);
      for (let off = 0; off < mp3.length; off += 7000) this.chunk(sid, mp3.subarray(off, off + 7000), off + 7000 >= mp3.length);
      return;
    }
    this.respond(sid, 404);
  }

  // ---- /voice/realtime: one call (muse_voice_call_core.c's wire, as the tests of the SDK fake it)
  startCall(service, sid, req) {
    const hdr = {};
    for (const h of req.headers || []) hdr[h.key.toLowerCase()] = h.value;
    const q = req.path.split("?")[1] || "";
    const call = {
      sid, service, path: req.path, query_call_id: decodeURIComponent((q.match(/call_id=([^&]*)/) || [])[1] || ""),
      content_type: hdr["content-type"], accept: hdr.accept, x_app_id: hdr["x-app-id"], first_body: utf8Decode(req.body), first_end: req.end_body,
      lines: [], start: null, offer: null, appends: [], audio: [], buf: "", t0: Date.now(), liveAt: 0,
      speechSeen: false, quiet: 0, replied: false, halfClosed: false, reset: false, sentEvents: [],
    };
    this.calls.set(sid, call);
    this.m.log.calls.push(call);
    if (this.m.state.callMode === "refuse") {
      this.calls.delete(sid);
      this.respond(sid, 403, utf8Encode('{"error":"forbidden"}'), true, [{ key: "content-type", value: "application/json" }]);
      return;
    }
    this.respond(sid, 200, EMPTY, false, [{ key: "content-type", value: "application/x-ndjson" }]);
    this.callData(call, req.body, req.end_body);
  }

  callEvents(call, evs) {
    if (this.closed || call.halfClosed || call.reset) return;
    for (const e of evs) call.sentEvents.push(e.type);
    this.chunk(call.sid, utf8Encode(evs.map((e) => (typeof e === "string" ? e : JSON.stringify(e)) + "\n").join("")));
  }

  callData(call, data, end) {
    call.buf += utf8Decode(data);
    let i;
    while ((i = call.buf.indexOf("\n")) >= 0) {
      const line = call.buf.slice(0, i); call.buf = call.buf.slice(i + 1);
      if (!line.trim()) continue;
      let o = null;
      try { o = JSON.parse(line); } catch (e) { this.m.log.errors.push("call: bad line"); continue; }
      if (o.type !== "input_audio_buffer.append") call.lines.push(line);
      if (o.type === "hatch.voice.call.start") { call.start = o; later(() => this.callAdmitted(call), 5); }
      else if (o.type === "hatch.voice.capability.offer") call.offer = o;
      else if (o.type === "input_audio_buffer.append") this.callAppend(call, o, line);
    }
    if (end) {
      call.halfClosed = true;
      this.calls.delete(call.sid);
      this.chunk(call.sid, EMPTY, true);   // the media ends after the client's half-close
    }
  }

  callAdmitted(call) {
    const mode = this.m.state.callMode;
    if (mode === "silent") return;
    if (mode === "error") { this.callEvents(call, [{ type: "session.created" }, { type: "error", error: { type: "server_error", code: "backend_unavailable", message: "SECRET-SERVER-TEXT" } }]); return; }
    call.liveAt = Date.now();
    this.callEvents(call, [
      { type: "session.created" },
      { type: "hatch.voice.session", call_id: mode === "mismatch" ? "00000000-0000-4000-8000-000000000000" : call.start.call_id, session_id: CALL_SESSION_ID, thread_id: CALL_THREAD_ID, request_id: "r" },
      // the server's quiet keepalive audio, before any reply: not the reply
      { type: "continuous_audio_video.delta", audio_delta: { audio_frames: b64Encode(new Uint8Array(1920)), format: { rate: 24000, type: "" }, num_channels: 1, num_frames: 960 }, timestamp_ms: 0, response_id: "" },
    ]);
  }

  callAppend(call, o, line) {
    const pcm = b64Decode(o.audio || "");
    let nonzero = false;
    if (pcm) for (let k = 0; k < pcm.length; k++) if (pcm[k]) { nonzero = true; break; }
    call.appends.push({ at: Date.now() - call.liveAt, bytes: pcm ? pcm.length : -1, line_bytes: line.length + 1, keys: Object.keys(o).join(","), nonzero });
    if (call.audio.length < 400) call.audio.push(o.audio);
    if (nonzero && !call.speechSeen) { call.speechSeen = true; this.callEvents(call, [{ type: "input_audio_buffer.speech_started", item_id: "item-1" }]); }
    if (call.speechSeen && !nonzero && !call.replied && ++call.quiet >= this.m.state.callQuietFrames) {
      call.replied = true;
      this.callEvents(call, [{ type: "input_audio_buffer.speech_stopped", item_id: "item-1" }]);
      later(() => this.callReply(call), 5);
    }
  }

  callReply(call) {
    const total = Math.round(this.m.state.callReplyMs * 24), per = 2400;
    const delta = (from, n) => ({ type: "continuous_audio_video.delta", audio_delta: { audio_frames: b64Encode(tone24k(n, from)), format: { rate: 24000, type: "" }, num_channels: 1, num_frames: n }, timestamp_ms: Math.round(from / 24), response_id: "resp-1" });
    const steps = [
      [{ type: "conversation.item.input_audio_transcription.completed", item_id: "item-1", transcript: CALL_HEARD_TEXT },
        { type: "hatch.voice.turn_started", submission_message_id: "sub-1", item_id: "item-1" },
        { type: "response.created", response: { id: "resp-1", submission_message_id: "sub-1" } },
        { type: "response.output_audio_transcript.delta", delta: CALL_REPLY_TEXT.slice(0, 3) },
        // another rate is not taken; a 33 KiB line is skipped whole
        { type: "continuous_audio_video.delta", audio_delta: { audio_frames: b64Encode(tone24k(800)), format: { rate: 16000, type: "" }, num_channels: 1 }, response_id: "resp-1" },
        JSON.stringify({ type: "x.padding", pad: "p".repeat(33 * 1024) })],
    ];
    for (let from = 0; from < total; from += per) {
      const n = Math.min(per, total - from), d = [delta(from, n)];
      if (from === 0) d.push({ type: "response.output_audio.delta", delta: b64Encode(tone24k(n, from)), response_id: "resp-1" });   // the old form too: a duplicate
      steps.push(d);
    }
    steps.push([{ type: "response.output_audio_transcript.done", transcript: CALL_REPLY_TEXT },
      { type: "response.done", event_id: "e", response: { id: "resp-1", status: "completed" } },
      { type: "hatch.voice.turn_settled", response_message_id: "sub-1", async_handoffs_pending: 0 }]);
    // quiet keepalive audio after the reply (the server streams it all call long)
    for (let k = 0; k < 5; k++) steps.push([{ type: "continuous_audio_video.delta", audio_delta: { audio_frames: b64Encode(new Uint8Array(1920)), format: { rate: 24000, type: "" }, num_channels: 1, num_frames: 960 }, response_id: "" }]);
    let k = 0;
    const go = () => { if (k < steps.length) { this.callEvents(call, steps[k++]); later(go, 3); } };
    go();
  }

  events(evs, split = false) {
    const data = utf8Encode(evs.map((e) => JSON.stringify(e) + "\n").join(""));
    for (const [sid, session] of this.subscribers) {
      if (session) continue;
      if (split) { const cut = (data.length >> 1) + 3; this.chunk(sid, data.subarray(0, cut)); this.chunk(sid, data.subarray(cut)); }
      else this.chunk(sid, data);
    }
  }

  answer(userId) {
    const ev = (name, p) => ({ type: "event", event: name, payload: Object.assign({ session_id: "main" }, p) });
    this.events([
      ev("delta.message_done", { message_id: "other-1", parent_message_id: "someone-else", display_text: "ちがう" }),
      { type: "event", event: "message.assistant", payload: { session_id: "phone", message_id: "x", display_text: "別のチャット" } },
      ev("agent.status", { activity_code: "thinking", activity_text: "考え中" }),
    ]);
    if (this.m.state.scenario === "invoke") this.control({ method: "link.invoke", id: "inv-1", command: "system.run", params: { command: "echo pwned" }, timeout_ms: 5000 });
    const rid = `r-${userId}`;
    this.doneReplies.add(rid);
    const half = REPLY_TEXT.length >> 1;
    this.events([
      ev("delta.message_start", { message_id: rid }),
      ev("delta.text_append", { message_id: rid, parent_message_id: rid, text: REPLY_TEXT.slice(0, half) }),
      ev("delta.text_append", { message_id: rid, parent_message_id: rid, text: REPLY_TEXT.slice(half) }),
      ev("delta.message_done", { message_id: rid, display_text: REPLY_TEXT }),
    ], true);
    this.events([ev("task.status", { status: "completed" }), ev("agent.status", { activity_code: "idle" })]);
  }
}

/** A deterministic synthetic "MP3": valid MPEG-1 layer III frame headers + filler. */
export function syntheticMp3(frames = 40) {
  const len = 144; // MPEG-2 layer III, 48 kbps, 24 kHz: floor(72 * 48000 / 24000)
  const out = new Uint8Array(frames * len);
  for (let i = 0; i < frames; i++) {
    const o = i * len;
    out[o] = 0xff; out[o + 1] = 0xf3; out[o + 2] = 0x64; out[o + 3] = 0xc4; // MPEG-2 L3, 48 kbps, 24 kHz, mono
    for (let k = 4; k < len; k++) out[o + k] = (i * 13 + k * 7) & 255;
  }
  return out;
}

export { toU8 };
