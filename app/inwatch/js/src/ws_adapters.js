// WebSocket transport adapters. LinkSession only needs:
//
//   connect(url, headers) -> Promise<ws>
//   ws = {
//     kind:          "websocketfactory" | "gxws"
//     send(u8):      send one binary message (throws if the socket is gone)
//     close():       close; onclose fires once afterwards
//     onmessage:     (data: Uint8Array | string) => void   set by the caller
//     onclose:       (why: string) => void                  set by the caller
//     maxSendBytes:  largest message the transport carries in one piece (optional)
//   }
//
// Adapter 1, the emulator / newer Glyphix runtimes: @system.websocketfactory.
//   Verified in glyphix-emu (gx v0.11.0) by lab/probe:
//     ws = wsf.create({ url, header: { Authorization: 'Bearer ...' } })
//     ws.onopen(), ws.onmessage({ data, isBinary }), ws.onerror({ code, reason }),
//     ws.onclose({ code, reason }), ws.send({ data: ArrayBuffer | string }),
//     ws.close({ code, reason })
//   Binary messages arrive as SharedArrayBuffer. send({data: Uint8Array}) is
//   silently DROPPED: only an ArrayBuffer (exact bytes) is sent as binary.
//
// Adapter 2, the patched DT Ultra 4 Pro firmware: the gxws binding that the
// firmware patch puts on the empty system.test module (inwatch/fwpatch/src/gxws.c):
//     h  = mod.open(url, headerLines[, maxMsgSize])  -> handle (int) | -1   (blocks <= 5 s: MAS RPC)
//          headerLines = "Key:Value\r\n" per header
//     r  = mod.send(h, ArrayBuffer|string[, opcode])  -> int, < 0 = error  (blocks <= 5 s)
//          opcode is the phone's enum (WearPro iOS, 2026-12-13): 1 = binary frame, 2 = PING (see GXWS_SEND_OPCODE)
//          on the watch (G11 stage 5): returns the byte count; a string with no opcode goes out as a BINARY frame
//     r  = mod.close(h[, code[, reason]])             -> int               (blocks <= 3 s)
//     ev = mod.poll(h) -> undefined | { event, code, opcode, data, dropped }
//          event 0 = open (seen on the watch, code 200 = the HTTP status), 1 = message (seen), 2 = closed, 3 = error
//          data: string when opcode == 1, ArrayBuffer otherwise
//          data: undefined for an empty non-text event (open, local close)
//          dropped: events lost because the native queue (64 events / 200 KiB) was full
//     n  = mod.pending(h);  mod.free(h) after the close/error event;  mod.version "gxws-0.1"
//   The phone pushes events on the MAS thread; the binding queues them and JS
//   drains them here with a timer, so JS is never called off its thread.

import { toArrayBuffer, toU8 } from "./bytes.js";

/** "Key:Value\r\n" lines, the format the newer Glyphix runtime builds for websocket headers. */
export function headerLines(headers) {
  let s = "";
  for (const k of Object.keys(headers || {})) {
    const v = String(headers[k]);
    if (/[\r\n]/.test(k) || /[\r\n]/.test(v)) throw new Error("header names and values may not contain CR/LF");
    s += `${k}:${v}\r\n`;
  }
  return s;
}

function makeAdapter(kind) {
  const a = { kind, onmessage: null, onclose: null, closed: false };
  a._deliver = (d) => { if (!a.closed && a.onmessage) a.onmessage(d); };
  a._closed = (why) => {
    if (a.closed) return;
    a.closed = true;
    const f = a.onclose; a.onclose = null;
    if (f) f(why);
  };
  return a;
}

/**
 * Adapter 1: @system.websocketfactory.
 * opts: { openTimeoutMs = 15000, maxSendBytes = 0 }
 *   maxSendBytes  when set, the link keeps every message at most this big (2026-12-15: on the phone, the
 *                 first 16 KiB voice chunk ended the session; 10.5 KiB chunks are what reached Muse before)
 */
export function websocketFactoryConnector(wsf, { openTimeoutMs = 15000, maxSendBytes = 0 } = {}) {
  return (url, headers) => new Promise((resolve, reject) => {
    const a = makeAdapter("websocketfactory");
    if (maxSendBytes) a.maxSendBytes = maxSendBytes;
    let opened = false, settled = false, ws;
    const fail = (err) => { if (!settled) { settled = true; reject(err); } };
    const timer = setTimeout(() => { fail(new Error("websocket open timed out")); try { ws.close({ code: 1000, reason: "timeout" }); } catch (e) { /* gone */ } }, openTimeoutMs);
    try {
      ws = wsf.create({ url, header: headers || {} });
    } catch (e) { clearTimeout(timer); fail(e); return; }
    ws.onopen = () => {
      opened = true; clearTimeout(timer);
      if (!settled) { settled = true; resolve(a); }
    };
    ws.onmessage = (m) => {
      if (!m) return;
      if (m.isBinary || typeof m.data !== "string") a._deliver(toU8(m.data).slice());
      else a._deliver(m.data);
    };
    ws.onerror = (e) => {
      let more = "";
      try { more = JSON.stringify(e, (k, v) => (typeof v === "string" && v.length > 40 ? v.slice(0, 12) + "…" : v)).slice(0, 200); } catch (x) { more = String(e).slice(0, 120); }
      const why = `websocket error${e && e.code != null ? " " + e.code : ""}${e && e.reason ? ": " + e.reason : ""}${more && more !== "{}" ? " " + more : ""}`;
      if (!opened) { clearTimeout(timer); fail(new Error(why)); }
      a._closed(why);
    };
    ws.onclose = (c) => {
      const why = `code ${c && c.code != null ? c.code : "?"}${c && c.reason ? " " + c.reason : ""}`;
      if (!opened) { clearTimeout(timer); fail(new Error(`websocket closed before open (${why})`)); }
      a._closed(why);
    };
    a.send = (u8) => {
      if (a.closed) throw new Error("websocket is closed");
      ws.send({ data: toArrayBuffer(u8) });
    };
    a.close = () => {
      if (a.closed) return;
      try { ws.close({ code: 1000, reason: "bye" }); } catch (e) { /* already closed */ }
      // The runtime reports onclose; make sure the caller hears it even if it does not.
      setTimeout(() => a._closed("closed by client"), 2000);
    };
  });
}

/** Largest message gxws is asked to carry: one Noise transport message (<= 65535 B) + framing slack. */
export const GXWS_MAX_MESSAGE = 66 * 1024;

/**
 * Adapter 2: the gxws native binding of the patched firmware.
 * opts:
 *   pollMs            drain interval (default 20 ms)
 *   maxMessageSize    passed to open() (native default 25600). Default 66 KiB: a Noise message is at most
 *                     65535 bytes, and the native queue (QMAX_BYTES 200 KiB) then holds 3 of them
 *   openTimeoutMs     wait for the open event (default 10000)
 *   assumeOpenAfterMs if no open event but also no error arrives within this time
 *                     after a successful connect RPC, treat the socket as open
 *                     (event 0 = open, confirmed on the watch in G11 stage 5 with code 200). Default 3000; 0 disables.
 *   maxSendBytes      largest single message (MAS packets are ~12000 bytes; default 11000)
 *   freeGraceMs       delay between the close/error event and mod.free(h), so a MAS-thread notification
 *                     that is still running never meets a freed client (default 500)
 * Draining is two-phase: every native event is first moved into a JS array, then delivered (delivery
 * decrypts synchronously); the native queue is emptied again between deliveries, so a slow decrypt
 * does not let the 64-event / 200 KiB native queue overflow.
 */
// The opcode gxws/MAS send takes is the PHONE's enum, not the WebSocket opcode (G12 2026-12-13, WearPro iOS):
// 1 goes out as a BINARY frame with the exact bytes, 2 goes out as a PING (the server answers with a pong that
// carries the same bytes, which is why Noise "message 2" was our own 32-byte message 1).
export const GXWS_SEND_OPCODE = 1;

export function gxwsConnector(mod, { pollMs = 20, maxMessageSize = GXWS_MAX_MESSAGE, openTimeoutMs = 10000, assumeOpenAfterMs = 3000, maxSendBytes = 11000, freeGraceMs = 500, sendOpcode = GXWS_SEND_OPCODE } = {}) {
  return (url, headers) => new Promise((resolve, reject) => {
    const a = makeAdapter("gxws");
    a.maxSendBytes = maxSendBytes;
    let h;
    try { h = mod.open(url, headerLines(headers), maxMessageSize); } catch (e) { reject(e); return; }
    if (typeof h !== "number" || h < 0 || h === -1) { reject(new Error("gxws open failed")); return; }
    let opened = false, settled = false, ended = false, freed = false, lastDropped = 0;
    const q = [];
    const t0 = Date.now();
    const freeNow = () => {
      if (freed) return;
      freed = true;
      try { mod.free(h); } catch (e) { /* ignore */ }
    };
    // No more polling; free the native socket after a grace period.
    const finish = () => {
      if (ended) return;
      ended = true;
      clearInterval(timer);
      q.length = 0;
      if (freeGraceMs > 0) setTimeout(freeNow, freeGraceMs); else freeNow();
    };
    const open = () => {
      if (opened) return;
      opened = true;
      if (!settled) { settled = true; resolve(a); }
    };
    const fail = (err) => { if (!settled) { settled = true; reject(err); } };
    // phase 1: native queue -> q. false if the session had to end (overflow).
    const pull = () => {
      for (let i = 0; i < 256 && q.length < 512 && !ended; i++) {
        let ev;
        try { ev = mod.poll(h); } catch (e) { ev = { event: 3, code: -1, data: String(e) }; }
        if (!ev) return true;
        if (typeof ev.dropped === "number" && ev.dropped > lastDropped) {
          // A lost frame breaks the Noise nonce sequence: the session cannot continue.
          lastDropped = ev.dropped;
          const why = `native event queue overflowed (${ev.dropped} dropped)`;
          fail(new Error(why)); a._closed(why);
          try { mod.close(h, 1011, "overflow"); } catch (e) { /* ignore */ }
          finish();
          return false;
        }
        q.push(ev);
        if (ev.event === 2 || ev.event === 3) return true; // nothing useful follows a close
      }
      return !ended;
    };
    // phase 2: one event
    const handle = (ev) => {
      const e = ev.event;
      if (e === 0) { open(); return; }
      if (e === 2 || e === 3) {
        const text = typeof ev.data === "string" ? ev.data : "";
        const why = e === 2 ? `closed (code ${ev.code})` : `error ${ev.code}${text ? ": " + text : ""}`;
        if (!opened) fail(new Error(`websocket ${why}`));
        a._closed(why);
        finish();
        return;
      }
      // event 1 (message), or an unknown event carrying data. gxws gives data undefined for an
      // empty non-text event (it never allocates a zero-length ArrayBuffer).
      if (ev.data == null) return;
      // event 4 / opcode 9-10: a ping or pong (seen on the watch: event 4, opcode 10, the bytes of our own
      // ping). Never a message: delivering it once made Noise read our message 1 as message 2.
      if (e === 4 || ev.opcode === 9 || ev.opcode === 10) return;
      open();
      if (ev.opcode === 1 || typeof ev.data === "string") a._deliver(String(ev.data));
      else a._deliver(toU8(ev.data).slice());
    };
    const drain = () => {
      if (ended) return;
      if (!pull()) return;
      // At most 1024 events per tick, so a source that never runs dry cannot hang the JS thread.
      for (let budget = 1024; q.length && !ended && budget > 0; budget--) {
        handle(q.shift());
        if (!ended && !pull()) return; // keep the native queue empty while JS decrypts
      }
      if (!opened && !settled && !ended) {
        const waited = Date.now() - t0;
        if (assumeOpenAfterMs > 0 && waited >= assumeOpenAfterMs) open();
        else if (waited >= openTimeoutMs) {
          fail(new Error("websocket open timed out"));
          try { mod.close(h, 1000, "timeout"); } catch (e) { /* ignore */ }
          a._closed("open timed out");
          finish();
        }
      }
    };
    const timer = setInterval(drain, pollMs);
    a.send = (u8) => {
      if (a.closed) throw new Error("websocket is closed");
      if (u8.length > maxSendBytes) throw new Error(`message of ${u8.length} bytes exceeds the MAS limit (${maxSendBytes})`);
      const r = mod.send(h, toArrayBuffer(u8), sendOpcode);
      if (typeof r === "number" && r < 0) throw new Error(`gxws send failed (${r})`);
    };
    a.close = () => {
      if (a.closed) return;
      try { mod.close(h, 1000, "bye"); } catch (e) { /* ignore */ }
      drain();
      // The native close emits event 2 locally on success; end anyway if it never comes.
      setTimeout(() => { a._closed("closed by client"); finish(); }, 3000);
    };
    drain();
  });
}

/** Pick the transport: the gxws binding when present, else @system.websocketfactory. */
export function pickConnector({ gxws = null, websocketfactory = null, prefer = "auto", gxwsOptions = {}, wsfOptions = {} } = {}) {
  const hasGx = gxws && typeof gxws.open === "function" && typeof gxws.poll === "function";
  const hasWsf = websocketfactory && typeof websocketfactory.create === "function";
  if ((prefer === "gxws" || prefer === "auto") && hasGx) return { kind: "gxws", connect: gxwsConnector(gxws, gxwsOptions) };
  if ((prefer === "websocketfactory" || prefer === "auto") && hasWsf) return { kind: "websocketfactory", connect: websocketFactoryConnector(websocketfactory, wsfOptions) };
  throw new Error(`no WebSocket transport available (prefer=${prefer})`);
}
