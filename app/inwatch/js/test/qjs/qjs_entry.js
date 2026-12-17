// QuickJS test entry (bundled by run_qjs.mjs with tools/bundle.mjs into a
// plain script). Runs on the watch's engine version (QuickJS 2021-03-27, no
// BigInt) via test/qjs/build/qjsrun2021, and on stock qjs.
//  1. engine checks (no BigInt / TextEncoder / crypto needed)
//  2. SDK handshake transcript: msg1/msg2/msg3, hashes, transport check (byte exact)
//  3. envelope + framing + transport vectors (subset sizes, sha256 compare)
//  4. full museDirect.ask loopback over mocked websocketfactory and gxws
//  5. automatic crypto choice: native (crypto_bind.c-shaped mock) when present and correct, JS otherwise
// Heap: prints the JS-runtime heap peak for the client-only handshake and for
// a whole ask (that number also contains the in-process fake VM).
import { HS, W } from "./build/vectors.js";
import { NoiseXXInitiator, CipherState } from "../../src/noise.js";
import { createJsCryptoProvider, createAutoCryptoProvider } from "../../src/crypto_provider.js";
import { encodeNoiseFrames } from "../../src/framing.js";
import { NoiseTransport } from "../../src/transport.js";
import * as E from "../../src/envelope.js";
import { toHex, fromHex, b64Encode, pyJson, utf8Encode, pyJsonWithB64, pyJsonB64Parts } from "../../src/bytes.js";
import NC from "../../src/noisecrypto.js";
import { runLoopback, checkLoopback } from "../support/loopback.js";

const results = [];
const hasHeap = typeof __heap === "function";
const clock = typeof __now === "function" ? __now : () => Date.now();
const heap = () => (hasHeap ? __heap() : { used: 0, peak: 0 });
const resetPeak = () => { if (hasHeap) __heapResetPeak(); };
function check(name, cond, extra) { results.push({ name, ok: !!cond }); console.log((cond ? "PASS " : "FAIL ") + name + (extra ? " " + extra : "")); }
const sha = (b) => toHex(NC.sha256(b));
const data = (n, seed) => { const o = new Uint8Array(n); for (let i = 0; i < n; i++) o[i] = (i * 7 + seed) % 251; return o; };
function idParts(dec) { // decimal int64 string -> {hi, lo} without BigInt
  let neg = dec[0] === "-"; let s = neg ? dec.slice(1) : dec;
  let hi = 0, lo = 0;
  for (const ch of s) { // (hi,lo) = (hi,lo)*10 + d, mod 2^64
    const d = ch.charCodeAt(0) - 48;
    const l = lo * 10 + d; const carry = Math.floor(l / 4294967296);
    lo = l >>> 0; hi = (hi * 10 + carry) >>> 0;
  }
  if (neg) { lo = (~lo + 1) >>> 0; hi = (~hi + (lo === 0 ? 1 : 0)) >>> 0; }
  return { hi, lo };
}

async function main() {
  check("engine: BigInt undefined or unused", true, "BigInt=" + typeof BigInt);
  check("engine: no TextEncoder needed", true, "TextEncoder=" + typeof TextEncoder);
  const P = createJsCryptoProvider({ x25519Slice: 16 });

  // ---- handshake vectors (client side only: heap of the watch's work) ----
  for (const c of HS.cases) {
    const h0 = heap(); resetPeak();
    const t0 = clock();
    const ini = new NoiseXXInitiator(P, { e: { priv: fromHex(c.initiator_ephemeral_private_hex), pub: fromHex(c.initiator_ephemeral_public_hex) }, s: { priv: fromHex(c.initiator_static_private_hex), pub: fromHex(c.initiator_static_public_hex) } });
    const m1 = await ini.writeMessage1(fromHex(c.msg1_payload_hex));
    const p2 = await ini.readMessage2(fromHex(c.msg2_wire_hex));
    const m3 = await ini.writeMessage3(fromHex(c.msg3_payload_hex));
    const [send, recv] = ini.split();
    const ms = clock() - t0;
    const hp = heap().peak - h0.used;
    const tc = c.transport_check;
    check(`handshake ${c.name}: msg1`, toHex(m1) === c.msg1_wire_hex);
    check(`handshake ${c.name}: msg2 payload`, toHex(p2) === c.msg2_payload_hex);
    check(`handshake ${c.name}: msg3`, toHex(m3) === c.msg3_wire_hex);
    check(`handshake ${c.name}: final hash`, toHex(ini.handshakeHash) === c.final_handshake_hash_hex);
    check(`handshake ${c.name}: transport i->r`, toHex(send.encryptWithAd(new Uint8Array(0), fromHex(tc.initiator_to_responder_plaintext_hex))) === tc.initiator_to_responder_hex);
    check(`handshake ${c.name}: transport r->i`, toHex(recv.decryptWithAd(new Uint8Array(0), fromHex(tc.responder_to_initiator_hex))) === tc.responder_to_initiator_plaintext_hex);
    console.log(`METRIC handshake_${c.name}_ms=${ms.toFixed(1)} heap_delta_peak=${hp}`);
  }

  // ---- envelope / framing / transport ----
  let envOk = true;
  for (const c of W.envelope) {
    const fr = E.decodeServiceFrame(fromHex(c.service_frame_hex));
    envOk = envOk && toHex(E.encodeServiceFrame(fr)) === c.service_frame_hex && toHex(E.encodeServiceRequest(6, fromHex(c.service_frame_hex))) === c.service_request_gadget_hex;
  }
  check(`envelope vectors (${W.envelope.length})`, envOk);
  let frOk = true, nfr = 0;
  for (const c of W.framing) {
    const frames = encodeNoiseFrames(data(c.size, c.seed), idParts(c.chunk_id));
    nfr++;
    frOk = frOk && frames.length === c.count && frames.every((f, i) => sha(f) === c.sha256[i]);
  }
  check(`framing vectors (${nfr}, incl. extreme int64 chunk ids)`, frOk);
  const T = W.transport;
  let next = T.first_chunk_id;
  const t = new NoiseTransport(new CipherState(P, fromHex(T.k_send_hex)), new CipherState(P, fromHex(T.k_recv_hex)), { chunkId: () => next++ });
  let trOk = true;
  for (const s of T.steps) {
    const headers = (s.headers || []).map(([key, value]) => ({ key, value }));
    let frames;
    if (s.op === "start_stream") frames = t.httpRequest(s.verb, s.path, { service: s.service, headers, endBody: false }).frames;
    else if (s.op === "request") frames = t.httpRequest(s.verb, s.path, { body: fromHex(s.body_hex), service: s.service, headers }).frames;
    else if (s.op === "body_chunk") frames = t.bodyChunk(s.stream_id, fromHex(s.data_hex), { service: s.service, endBody: s.end_body });
    else frames = t.reset(s.stream_id, { service: s.service, reason: s.reason, code: s.code });
    trOk = trOk && frames.length === s.ciphertext_sha256.length && frames.every((f, i) => sha(f) === s.ciphertext_sha256[i]);
  }
  check(`transport ciphertext vectors (${T.steps.length} steps)`, trOk);

  // ---- whole ask, both transports ----
  for (const transport of ["websocketfactory", "gxws"]) {
    const h0 = heap(); resetPeak();
    const t0 = clock();
    try {
      const r = await runLoopback({ transport, provider: createJsCryptoProvider({ x25519Slice: 16 }) });
      const fails = checkLoopback(r, { transport });
      check(`museDirect.ask loopback over ${transport}`, fails.length === 0, fails.join("; "));
      console.log(`METRIC ask_${transport}_total_ms=${(clock() - t0).toFixed(0)} handshake_ms=${r.result.timing.handshake_ms} heap_delta_peak_incl_fake=${heap().peak - h0.used}`);
    } catch (e) {
      check(`museDirect.ask loopback over ${transport}`, false, String(e && e.stack || e));
    }
  }
  // a long reply: ~200 KB of TTS MP3 (about 33 s of 48 kbps speech)
  {
    const h0 = heap(); resetPeak();
    try {
      const r = await runLoopback({ transport: "websocketfactory", mp3Frames: 1400, provider: createJsCryptoProvider({ x25519Slice: 16 }) });
      const fails = checkLoopback(r, { transport: "websocketfactory" });
      check("museDirect.ask loopback with a 201600-byte MP3", fails.length === 0, fails.join("; "));
      console.log(`METRIC ask_200k_mp3 heap_delta_peak_incl_fake=${heap().peak - h0.used}`);
    } catch (e) { check("museDirect.ask loopback with a 201600-byte MP3", false, String(e && e.stack || e)); }
  }
  // sender side only: the voice note body as link.sendVoice builds it
  {
    const w = new Uint8Array(96044); for (let i = 0; i < w.length; i++) w[i] = (i * 7) & 0xff;
    const h0 = heap(); resetPeak();
    const body = utf8Encode(pyJson({ message: "", device_id: "x", items: [{ type: "file", mime_type: "audio/wav", filename: "voice_note.wav", data_base64: b64Encode(w) }] }));
    console.log(`METRIC voice_body_96k sender_peak=${heap().peak - h0.used} body=${body.length}`);
    const h1 = heap(); resetPeak();
    const body2 = pyJsonWithB64({ message: "", device_id: "x", items: [{ type: "file", mime_type: "audio/wav", filename: "voice_note.wav", data_base64: "\u0000m\u0000" }] }, "\u0000m\u0000", w);
    check("pyJsonWithB64 builds the same voice body", body2.length === body.length && toHex(body2.subarray(0, 64)) === toHex(body.subarray(0, 64)) && toHex(body2.subarray(-64)) === toHex(body.subarray(-64)));
    {
      const src = pyJsonB64Parts({ message: "", device_id: "x", items: [{ type: "file", mime_type: "audio/wav", filename: "voice_note.wav", data_base64: "\u0000m\u0000" }] }, "\u0000m\u0000", w, 1001);
      const got = new Uint8Array(src.length); let off = 0, p;
      while ((p = src.next())) { got.set(p, off); off += p.length; }
      check("pyJsonB64Parts gives the same voice body in pieces", off === body2.length && toHex(got) === toHex(body2));
    }
    console.log(`METRIC voice_body_96k_direct sender_peak=${heap().peak - h1.used}`);
  }
  // voice questions as the watch records them (PCM in a WAV header): heap cost per format
  for (const [label, rate, bits, secs] of [["16k16_3s", 16000, 16, 3], ["8k16_3s", 8000, 16, 3], ["8k8_3s", 8000, 8, 3], ["8k8_6s", 8000, 8, 6]]) {
    const n = rate * (bits / 8) * secs, w = new Uint8Array(44 + n), dv = new DataView(w.buffer);
    const tag = (o, t) => { for (let i = 0; i < 4; i++) w[o + i] = t.charCodeAt(i); };
    tag(0, "RIFF"); dv.setUint32(4, 36 + n, true); tag(8, "WAVE"); tag(12, "fmt "); dv.setUint32(16, 16, true); dv.setUint16(20, 1, true); dv.setUint16(22, 1, true);
    dv.setUint32(24, rate, true); dv.setUint32(28, rate * bits / 8, true); dv.setUint16(32, bits / 8, true); dv.setUint16(34, bits, true); tag(36, "data"); dv.setUint32(40, n, true);
    for (let i = 44; i < w.length; i++) w[i] = (i * 7) & 0xff;
    const h0 = heap(); resetPeak();
    try {
      const r = await runLoopback({ transport: "gxws", wav: w, provider: createJsCryptoProvider({ x25519Slice: 16 }) });
      const fails = checkLoopback(r, { transport: "gxws" });
      console.log(`METRIC voice_${label} bytes=${w.length} ok=${fails.length === 0} heap_delta_peak_incl_fake=${heap().peak - h0.used}`);
    } catch (e) { console.log(`METRIC voice_${label} error ${e && e.message}`); }
  }
  // ---- automatic crypto choice on the watch engine ----
  {
    const isAB = (x) => x instanceof ArrayBuffer;
    const mk = (broken) => ({
      cryptoVersion: "gxcrypto-0.1",
      x25519(a, b) {
        if (!isAB(a) || !isAB(b)) return null;
        const o = NC.scalarMult(new Uint8Array(a), new Uint8Array(b));
        if (o.every((x) => x === 0)) return null;
        if (broken) o[1] ^= 4;
        return o.slice().buffer;
      },
      aesgcmSeal(k, n, ad, pt) { return new NC.Gcm(new Uint8Array(k)).seal(new Uint8Array(n), new Uint8Array(ad || new ArrayBuffer(0)), new Uint8Array(pt)).slice().buffer; },
      aesgcmOpen(k, n, ad, ct) {
        try { const p = new NC.Gcm(new Uint8Array(k)).open(new Uint8Array(n), new Uint8Array(ad || new ArrayBuffer(0)), new Uint8Array(ct)); return p.length ? p.slice().buffer : 0; } catch (e) { return null; }
      },
      random(n) { const o = new Uint8Array(n); for (let i = 0; i < n; i++) o[i] = (Math.random() * 256) | 0; return o.buffer; },
    });
    const stock = createAutoCryptoProvider({});
    check("auto crypto: stock (empty system.test) -> js", stock.name === "js" && stock.native.x25519 === "absent");
    const nat = createAutoCryptoProvider(mk(false));
    check("auto crypto: crypto_bind.c-shaped module -> native+js, self-tests ok", nat.name === "native+js" && nat.native.x25519 === "ok" && nat.native.aesgcm === "ok" && nat.native.trng === "ok" && nat.rngSource === "trng");
    const brk = createAutoCryptoProvider(mk(true));
    check("auto crypto: broken native x25519 -> rejected by the KAT, JS used for it", brk.native.x25519.indexOf("failed") === 0 && brk.native.aesgcm === "ok");
    try {
      const r = await runLoopback({ transport: "gxws", autoCrypto: true, cryptoMod: mk(false) });
      const fails = checkLoopback(r, { transport: "gxws" });
      check("museDirect.ask loopback over gxws with native crypto chosen automatically", fails.length === 0 && r.status.crypto === "native+js", fails.join("; ") + " crypto=" + r.status.crypto);
    } catch (e) { check("museDirect.ask loopback over gxws with native crypto chosen automatically", false, String(e && e.stack || e)); }
  }
  const bad = results.filter((r) => !r.ok).length;
  console.log(`QJS RESULT ${bad ? "FAIL" : "OK"} ${results.length - bad}/${results.length}`);
}
main().catch((e) => console.log("QJS RESULT FAIL exception " + (e && e.stack || e)));
