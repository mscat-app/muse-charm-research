// Copyright (c) Meta Platforms, Inc. and affiliates.
// Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
// Modified: ported from the Muse Gadgets SDK to JavaScript for this project (see THIRD_PARTY_NOTICES.md).
// Muse Noise protocol for the client (initiator) side, in WebCrypto-only JS.
//
// A port of the Muse Gadgets SDK's Python reference (Apache-2.0, Meta):
//   linux/src/musegadget/noise/_proto.py     protobuf wire helpers
//   linux/src/musegadget/noise/envelope.py   ServiceRequest/Response/Frame
//   linux/src/musegadget/noise/framing.py    NoiseTransportFrame chunking
//   linux/src/musegadget/noise/noise_xx.py   Noise_XX_25519_AESGCM_SHA256
//   linux/src/musegadget/noise/transport.py  NoiseTransport
// Every function here is checked byte for byte against the SDK in test/unit.

const S = globalThis.crypto.subtle;
const te = new TextEncoder();
const td = new TextDecoder("utf-8", { fatal: true });

export class ProtoError extends Error {}
export class NoiseProtocolError extends Error {}

export function concat(...parts) {
  let n = 0;
  for (const p of parts) n += p.length;
  const out = new Uint8Array(n);
  let i = 0;
  for (const p of parts) { out.set(p, i); i += p.length; }
  return out;
}

// ---------------------------------------------------------------- protobuf --

const WIRE_VARINT = 0, WIRE_FIXED64 = 1, WIRE_DELIMITED = 2, WIRE_FIXED32 = 5;
const U64 = (1n << 64n) - 1n;

function validField(n) {
  return n !== 0 && n <= (1 << 29) - 1 && !(n >= 19000 && n <= 19999);
}

function varint(value) {
  let v = BigInt(value);
  if (v < 0n) throw new ProtoError("varint value must be non-negative");
  if (v > U64) throw new ProtoError("varint value exceeds uint64 range");
  const out = [];
  for (;;) {
    const byte = Number(v & 0x7fn);
    v >>= 7n;
    if (v) out.push(byte | 0x80); else { out.push(byte); return Uint8Array.from(out); }
  }
}

function key(field, wire) {
  if (!validField(field)) throw new ProtoError("invalid field number");
  return varint((field << 3) | wire);
}

const varintField = (f, v) => concat(key(f, WIRE_VARINT), varint(v));
function int64Field(f, v) {
  v = BigInt(v);
  if (v < -(1n << 63n) || v > (1n << 63n) - 1n) throw new ProtoError("int64 value out of range");
  return varintField(f, v & U64);
}
function int32Field(f, v) {
  v = BigInt(v);
  if (v < -(1n << 31n) || v > (1n << 31n) - 1n) throw new ProtoError("int32 value out of range");
  return varintField(f, v & U64);
}
function uint32Field(f, v) {
  if (v < 0 || v > 0xffffffff) throw new ProtoError("uint32 value out of range");
  return varintField(f, v);
}
const boolField = (f, v) => varintField(f, v ? 1 : 0);
const delimitedField = (f, payload) => concat(key(f, WIRE_DELIMITED), varint(payload.length), payload);
const stringField = (f, s) => delimitedField(f, te.encode(s));

function readVarint(data, off) {
  let value = 0n, shift = 0n;
  for (let i = 0; i < 10; i++) {
    if (off >= data.length) throw new ProtoError("truncated varint");
    const b = data[off++];
    if (i === 9 && (b & 0xfe) !== 0) throw new ProtoError("malformed varint");
    value |= BigInt(b & 0x7f) << shift;
    if ((b & 0x80) === 0) return [value, off];
    shift += 7n;
  }
  throw new ProtoError("malformed varint");
}

function readKey(data, off) {
  let k;
  [k, off] = readVarint(data, off);
  const field = Number(k >> 3n), wire = Number(k & 7n);
  if (!validField(field)) throw new ProtoError("invalid field number");
  if (![WIRE_VARINT, WIRE_FIXED64, WIRE_DELIMITED, WIRE_FIXED32].includes(wire)) throw new ProtoError("invalid wire type");
  return [field, wire, off];
}

function readDelimited(data, off) {
  let len;
  [len, off] = readVarint(data, off);
  const end = off + Number(len);
  if (len > BigInt(data.length) || end > data.length) throw new ProtoError("truncated delimited field");
  return [data.subarray(off, end), end];
}

function skipField(data, off, wire) {
  if (wire === WIRE_VARINT) return readVarint(data, off)[1];
  if (wire === WIRE_FIXED64) { if (off + 8 > data.length) throw new ProtoError("truncated fixed64 field"); return off + 8; }
  if (wire === WIRE_DELIMITED) return readDelimited(data, off)[1];
  if (wire === WIRE_FIXED32) { if (off + 4 > data.length) throw new ProtoError("truncated fixed32 field"); return off + 4; }
  throw new ProtoError("invalid wire type");
}

function decInt64(v) {
  if (v > U64) throw new ProtoError("int64 wire value exceeds uint64 range");
  return v >= 1n << 63n ? v - (1n << 64n) : v;
}
function decInt32(v) {
  const s = decInt64(v);
  if (s < -(1n << 31n) || s > (1n << 31n) - 1n) throw new ProtoError("int32 value out of range");
  return Number(s);
}
function decUint32(v) {
  if (v > 0xffffffffn) throw new ProtoError("uint32 value out of range");
  return Number(v);
}
function decString(raw) {
  try { return td.decode(raw); } catch { throw new ProtoError("invalid utf-8 string"); }
}
function expectWire(actual, expected, what) {
  if (actual !== expected) throw new ProtoError(`${what} wrong wire type`);
}

// ---------------------------------------------------------------- envelope --

export const ServiceType = { daemon: 0, sentinel: 1, vault: 2, authd: 3, gadget: 6 };
const SERVICE_TYPES = new Set(Object.values(ServiceType));
export const ResetCode = { CODE_UNSPECIFIED: 0, CANCELLED: 1, TIMEOUT: 2, PROTOCOL_ERROR: 3, REFUSED_STREAM: 4, INTERNAL_ERROR: 5, SERVICE_UNAVAILABLE: 6 };
const RESET_CODES = new Set(Object.values(ResetCode));

function encodeHeader(h) {
  const parts = [];
  if (h.key) parts.push(stringField(1, h.key));
  if (h.value) parts.push(stringField(2, h.value));
  return concat(...parts);
}

function decodeHeader(data) {
  let k = "", v = "", off = 0, f, w, raw;
  while (off < data.length) {
    [f, w, off] = readKey(data, off);
    if (f === 1) { expectWire(w, WIRE_DELIMITED, "Header.key"); [raw, off] = readDelimited(data, off); k = decString(raw); }
    else if (f === 2) { expectWire(w, WIRE_DELIMITED, "Header.value"); [raw, off] = readDelimited(data, off); v = decString(raw); }
    else off = skipField(data, off, w);
  }
  return { key: k, value: v };
}

export function encodeApplicationRequest(r) {
  const parts = [];
  if (r.verb) parts.push(stringField(1, r.verb));
  if (r.path) parts.push(stringField(2, r.path));
  for (const h of r.headers || []) parts.push(delimitedField(3, encodeHeader(h)));
  if (r.body && r.body.length) parts.push(delimitedField(4, r.body));
  if (r.end_body) parts.push(boolField(5, true));
  return concat(...parts);
}

export function decodeApplicationRequest(data) {
  const r = { verb: "", path: "", headers: [], body: new Uint8Array(0), end_body: false };
  let off = 0, f, w, raw;
  while (off < data.length) {
    [f, w, off] = readKey(data, off);
    if (f === 1) { expectWire(w, WIRE_DELIMITED, "ApplicationRequest.verb"); [raw, off] = readDelimited(data, off); r.verb = decString(raw); }
    else if (f === 2) { expectWire(w, WIRE_DELIMITED, "ApplicationRequest.path"); [raw, off] = readDelimited(data, off); r.path = decString(raw); }
    else if (f === 3) { expectWire(w, WIRE_DELIMITED, "ApplicationRequest.headers"); [raw, off] = readDelimited(data, off); r.headers.push(decodeHeader(raw)); }
    else if (f === 4) { expectWire(w, WIRE_DELIMITED, "ApplicationRequest.body"); [r.body, off] = readDelimited(data, off); }
    else if (f === 5) { expectWire(w, WIRE_VARINT, "ApplicationRequest.end_body"); [raw, off] = readVarint(data, off); r.end_body = raw !== 0n; }
    else off = skipField(data, off, w);
  }
  return r;
}

export function encodeApplicationResponse(r) {
  const parts = [];
  if (r.status) parts.push(int32Field(1, r.status));
  for (const h of r.headers || []) parts.push(delimitedField(2, encodeHeader(h)));
  if (r.body && r.body.length) parts.push(delimitedField(3, r.body));
  if (r.end_body) parts.push(boolField(4, true));
  return concat(...parts);
}

export function decodeApplicationResponse(data) {
  const r = { status: 0, headers: [], body: new Uint8Array(0), end_body: false };
  let off = 0, f, w, raw;
  while (off < data.length) {
    [f, w, off] = readKey(data, off);
    if (f === 1) { expectWire(w, WIRE_VARINT, "ApplicationResponse.status"); [raw, off] = readVarint(data, off); r.status = decInt32(raw); }
    else if (f === 2) { expectWire(w, WIRE_DELIMITED, "ApplicationResponse.headers"); [raw, off] = readDelimited(data, off); r.headers.push(decodeHeader(raw)); }
    else if (f === 3) { expectWire(w, WIRE_DELIMITED, "ApplicationResponse.body"); [r.body, off] = readDelimited(data, off); }
    else if (f === 4) { expectWire(w, WIRE_VARINT, "ApplicationResponse.end_body"); [raw, off] = readVarint(data, off); r.end_body = raw !== 0n; }
    else off = skipField(data, off, w);
  }
  return r;
}

export function encodeBodyChunk(c) {
  const parts = [];
  if (c.data && c.data.length) parts.push(delimitedField(1, c.data));
  if (c.end_body) parts.push(boolField(2, true));
  return concat(...parts);
}

export function decodeBodyChunk(data) {
  const c = { data: new Uint8Array(0), end_body: false };
  let off = 0, f, w, raw;
  while (off < data.length) {
    [f, w, off] = readKey(data, off);
    if (f === 1) { expectWire(w, WIRE_DELIMITED, "BodyChunk.data"); [c.data, off] = readDelimited(data, off); }
    else if (f === 2) { expectWire(w, WIRE_VARINT, "BodyChunk.end_body"); [raw, off] = readVarint(data, off); c.end_body = raw !== 0n; }
    else off = skipField(data, off, w);
  }
  return c;
}

export function encodeReset(r) {
  const code = r.code ?? 0;
  if (!RESET_CODES.has(code)) throw new ProtoError("unknown reset code");
  const parts = [];
  if (code !== 0) parts.push(int32Field(1, code));
  if (r.reason) parts.push(stringField(2, r.reason));
  return concat(...parts);
}

export function decodeReset(data) {
  const r = { code: 0, reason: "" };
  let off = 0, f, w, raw;
  while (off < data.length) {
    [f, w, off] = readKey(data, off);
    if (f === 1) {
      expectWire(w, WIRE_VARINT, "Reset.code"); [raw, off] = readVarint(data, off);
      const code = decInt32(raw);
      if (!RESET_CODES.has(code)) throw new ProtoError("unknown reset code");
      r.code = code;
    } else if (f === 2) { expectWire(w, WIRE_DELIMITED, "Reset.reason"); [raw, off] = readDelimited(data, off); r.reason = decString(raw); }
    else off = skipField(data, off, w);
  }
  return r;
}

// frame = { stream_id, kind: "request"|"response"|"body_chunk"|"reset"|null, value }
export function encodeServiceFrame(frame) {
  const parts = [];
  if (frame.stream_id) parts.push(int64Field(1, frame.stream_id));
  if (frame.kind == null) {
    if (frame.value != null) throw new ProtoError("ServiceFrame value provided without kind");
  } else if (frame.kind === "request") parts.push(delimitedField(2, encodeApplicationRequest(frame.value)));
  else if (frame.kind === "response") parts.push(delimitedField(3, encodeApplicationResponse(frame.value)));
  else if (frame.kind === "body_chunk") parts.push(delimitedField(4, encodeBodyChunk(frame.value)));
  else if (frame.kind === "reset") parts.push(delimitedField(5, encodeReset(frame.value)));
  else throw new ProtoError("unknown ServiceFrame kind");
  return concat(...parts);
}

export function decodeServiceFrame(data) {
  const fr = { stream_id: 0, kind: null, value: null };
  let off = 0, f, w, raw;
  while (off < data.length) {
    [f, w, off] = readKey(data, off);
    if (f === 1) { expectWire(w, WIRE_VARINT, "ServiceFrame.stream_id"); [raw, off] = readVarint(data, off); fr.stream_id = Number(decInt64(raw)); }
    else if (f === 2) { expectWire(w, WIRE_DELIMITED, "ServiceFrame.request"); [raw, off] = readDelimited(data, off); fr.kind = "request"; fr.value = decodeApplicationRequest(raw); }
    else if (f === 3) { expectWire(w, WIRE_DELIMITED, "ServiceFrame.response"); [raw, off] = readDelimited(data, off); fr.kind = "response"; fr.value = decodeApplicationResponse(raw); }
    else if (f === 4) { expectWire(w, WIRE_DELIMITED, "ServiceFrame.body_chunk"); [raw, off] = readDelimited(data, off); fr.kind = "body_chunk"; fr.value = decodeBodyChunk(raw); }
    else if (f === 5) { expectWire(w, WIRE_DELIMITED, "ServiceFrame.reset"); [raw, off] = readDelimited(data, off); fr.kind = "reset"; fr.value = decodeReset(raw); }
    else off = skipField(data, off, w);
  }
  return fr;
}

export function encodeServiceRequest(service, payload) {
  if (!SERVICE_TYPES.has(service)) throw new ProtoError("unknown service type");
  const parts = [];
  if (service !== 0) parts.push(varintField(1, service));
  if (payload.length) parts.push(delimitedField(2, payload));
  return concat(...parts);
}

export function decodeServiceRequest(data) {
  const r = { service: 0, payload: new Uint8Array(0) };
  let off = 0, f, w, raw;
  while (off < data.length) {
    [f, w, off] = readKey(data, off);
    if (f === 1) {
      expectWire(w, WIRE_VARINT, "ServiceRequest.service"); [raw, off] = readVarint(data, off);
      const s = Number(raw);
      if (raw > 0xffffffffn || !SERVICE_TYPES.has(s)) throw new ProtoError("unknown service type");
      r.service = s;
    } else if (f === 2) { expectWire(w, WIRE_DELIMITED, "ServiceRequest.payload"); [r.payload, off] = readDelimited(data, off); }
    else off = skipField(data, off, w);
  }
  return r;
}

export function encodeServiceResponse(payload) {
  return payload.length ? delimitedField(1, payload) : new Uint8Array(0);
}

export function decodeServiceResponse(data) {
  let payload = new Uint8Array(0), off = 0, f, w;
  while (off < data.length) {
    [f, w, off] = readKey(data, off);
    if (f === 1) { expectWire(w, WIRE_DELIMITED, "ServiceResponse.payload"); [payload, off] = readDelimited(data, off); }
    else off = skipField(data, off, w);
  }
  return payload;
}

// ----------------------------------------------------------------- framing --

export const MAX_CHUNK_PAYLOAD = 65489;
export const MAX_TOTAL_CHUNKS = 256;
const MAX_PENDING_ASSEMBLIES = 16;
const MAX_ASSEMBLY_BYTES = 16 * 1024 * 1024;
const ASSEMBLY_TTL_MS = 60_000;

export function encodeNoiseFrame({ chunk_id = 0n, chunk_index = 0, total_chunks = 1, payload = new Uint8Array(0) }) {
  const parts = [];
  if (BigInt(chunk_id) !== 0n) parts.push(int64Field(1, chunk_id));
  if (chunk_index !== 0) parts.push(uint32Field(2, chunk_index));
  if (total_chunks !== 0) parts.push(uint32Field(3, total_chunks));
  if (payload.length) parts.push(delimitedField(4, payload));
  return concat(...parts);
}

export function decodeNoiseFrame(data) {
  const fr = { chunk_id: 0n, chunk_index: 0, total_chunks: 1, payload: new Uint8Array(0) };
  let off = 0, f, w, raw;
  while (off < data.length) {
    [f, w, off] = readKey(data, off);
    if (f === 1) { expectWire(w, WIRE_VARINT, "NoiseTransportFrame.chunk_id"); [raw, off] = readVarint(data, off); fr.chunk_id = decInt64(raw); }
    else if (f === 2) { expectWire(w, WIRE_VARINT, "NoiseTransportFrame.chunk_index"); [raw, off] = readVarint(data, off); fr.chunk_index = decUint32(raw); }
    else if (f === 3) { expectWire(w, WIRE_VARINT, "NoiseTransportFrame.total_chunks"); [raw, off] = readVarint(data, off); fr.total_chunks = decUint32(raw); }
    else if (f === 4) { expectWire(w, WIRE_DELIMITED, "NoiseTransportFrame.payload"); [fr.payload, off] = readDelimited(data, off); }
    else off = skipField(data, off, w);
  }
  return fr;
}

export function randomInt64() {
  const b = crypto.getRandomValues(new Uint8Array(8));
  return new DataView(b.buffer).getBigInt64(0);
}

export function encodeNoiseFrames(data, chunkId = null) {
  const id = chunkId == null ? randomInt64() : BigInt(chunkId);
  const total = Math.max(1, Math.ceil(data.length / MAX_CHUNK_PAYLOAD));
  if (total > MAX_TOTAL_CHUNKS) throw new Error(`payload too large for noise framing (${data.length} bytes)`);
  if (!data.length) return [encodeNoiseFrame({ chunk_id: id, chunk_index: 0, total_chunks: 1 })];
  const frames = [];
  for (let i = 0; i < total; i++) {
    frames.push(encodeNoiseFrame({
      chunk_id: id, chunk_index: i, total_chunks: total,
      payload: data.subarray(i * MAX_CHUNK_PAYLOAD, (i + 1) * MAX_CHUNK_PAYLOAD),
    }));
  }
  return frames;
}

export class NoiseFrameDecoder {
  constructor(now = () => Date.now()) { this.pending = new Map(); this.poisoned = false; this.now = now; }

  decode(bytes) {
    if (this.poisoned) throw new Error("NoiseFrameDecoder: poisoned after prior failure");
    try {
      const fr = decodeNoiseFrame(bytes);
      if (fr.total_chunks < 1 || fr.total_chunks > MAX_TOTAL_CHUNKS) throw new Error(`invalid totalChunks: ${fr.total_chunks}`);
      if (fr.chunk_index < 0 || fr.chunk_index >= fr.total_chunks) throw new Error("chunkIndex out of range");
      if (fr.payload.length > MAX_CHUNK_PAYLOAD) throw new Error("payload too large for noise frame");
      const now = this.now();
      for (const [id, a] of this.pending) if (now - a.created > ASSEMBLY_TTL_MS) this.pending.delete(id);
      let a = this.pending.get(fr.chunk_id);
      if (!a) {
        if (this.pending.size >= MAX_PENDING_ASSEMBLIES) throw new Error("too many pending noise frame assemblies");
        a = { chunks: new Map(), total: fr.total_chunks, bytes: 0, created: now };
        this.pending.set(fr.chunk_id, a);
      }
      if (a.total !== fr.total_chunks) { this.pending.delete(fr.chunk_id); throw new Error("inconsistent totalChunks for chunkId"); }
      if (a.chunks.has(fr.chunk_index)) { this.pending.delete(fr.chunk_id); throw new Error(`duplicate chunkIndex ${fr.chunk_index}`); }
      a.bytes += fr.payload.length;
      if (a.bytes > MAX_ASSEMBLY_BYTES) { this.pending.delete(fr.chunk_id); throw new Error("assembly exceeded byte budget"); }
      a.chunks.set(fr.chunk_index, fr.payload);
      if (a.chunks.size < a.total) return null;
      this.pending.delete(fr.chunk_id);
      if (a.total === 1) return a.chunks.get(0);
      const parts = [];
      for (let i = 0; i < a.total; i++) parts.push(a.chunks.get(i));
      return concat(...parts);
    } catch (e) {
      this.poisoned = true;
      throw e;
    }
  }
}

// ------------------------------------------------------------------ crypto --

const PROTOCOL_NAME = te.encode("Noise_XX_25519_AESGCM_SHA256");
const DH_LEN = 32, TAG_LEN = 16;
const MIN_MSG2_LEN = DH_LEN + (DH_LEN + TAG_LEN) + TAG_LEN;
const MAX_SAFE_NONCE = 2 ** 53 - 1;
const EMPTY = new Uint8Array(0);
const fromHex = (h) => Uint8Array.from(h.match(/../g) || [], (x) => parseInt(x, 16));
const LOW_ORDER = [
  "0000000000000000000000000000000000000000000000000000000000000000",
  "0100000000000000000000000000000000000000000000000000000000000000",
  "e0eb7a7c3b41b8ae1656e3faf19fc46ada098deb9c32b1fd866205165f49b800",
  "5f9c95bca3508c24b1d0b1559c83ef5b04445cc4581c8e86d8224eddd09f1157",
  "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
  "edffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
  "eeffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
].map(fromHex);
const PKCS8_X25519_PREFIX = fromHex("302e020100300506032b656e04220420");

function bytesEqual(a, b) {
  if (a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a[i] ^ b[i];
  return d === 0;
}

const sha256 = async (d) => new Uint8Array(await S.digest("SHA-256", d));
async function hmacSha256(k, d) {
  const key = await S.importKey("raw", k, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return new Uint8Array(await S.sign("HMAC", key, d));
}
async function hkdf2(ck, ikm) {
  const t = await hmacSha256(ck, ikm);
  const o1 = await hmacSha256(t, Uint8Array.of(1));
  const o2 = await hmacSha256(t, concat(o1, Uint8Array.of(2)));
  return [o1, o2];
}

/** X25519 key pair as { privateKey: CryptoKey, publicRaw: Uint8Array }. */
export async function generateKeyPair() {
  const kp = await S.generateKey({ name: "X25519" }, false, ["deriveBits"]);
  return { privateKey: kp.privateKey, publicRaw: new Uint8Array(await S.exportKey("raw", kp.publicKey)) };
}

/** Fixed key pair, for the SDK vectors only. */
export async function importKeyPair(privRaw, pubRaw) {
  const privateKey = await S.importKey("pkcs8", concat(PKCS8_X25519_PREFIX, privRaw), { name: "X25519" }, false, ["deriveBits"]);
  return { privateKey, publicRaw: pubRaw };
}

async function dh(kp, pubRaw) {
  if (pubRaw.length !== DH_LEN) throw new NoiseProtocolError("x25519: invalid public key length");
  for (const lo of LOW_ORDER) if (bytesEqual(pubRaw, lo)) throw new NoiseProtocolError("x25519: rejected low-order public key");
  const pub = await S.importKey("raw", pubRaw, { name: "X25519" }, false, []);
  const shared = new Uint8Array(await S.deriveBits({ name: "X25519", public: pub }, kp.privateKey, 256));
  if (bytesEqual(shared, new Uint8Array(32))) throw new NoiseProtocolError("x25519: DH produced all-zeros output");
  return shared;
}

/** One direction of the transport: AES-256-GCM, 96-bit nonce = 4 zero bytes + u64 BE counter. */
export class CipherState {
  constructor() { this.key = null; this.nonce = 0; this.poisoned = false; }

  async initializeKey(raw) {
    if (raw.length !== 32) throw new NoiseProtocolError("CipherState: AES-GCM key must be 32 bytes");
    this.key = await S.importKey("raw", raw, "AES-GCM", false, ["encrypt", "decrypt"]);
    this.nonce = 0;
  }

  hasKey() { return this.key !== null; }

  // The nonce is taken synchronously, so callers that start operations in
  // order get nonces in order even though WebCrypto resolves asynchronously.
  _nextIv() {
    if (this.poisoned) throw new NoiseProtocolError("CipherState: poisoned after prior failure");
    if (this.nonce >= MAX_SAFE_NONCE) { this.poisoned = true; throw new NoiseProtocolError("CipherState: nonce exhausted"); }
    const iv = new Uint8Array(12);
    new DataView(iv.buffer).setBigUint64(4, BigInt(this.nonce++));
    return iv;
  }

  async encryptWithAd(ad, plaintext) {
    if (!this.key) return plaintext;
    const iv = this._nextIv();
    try {
      return new Uint8Array(await S.encrypt({ name: "AES-GCM", iv, additionalData: ad }, this.key, plaintext));
    } catch (e) { this.poisoned = true; throw e; }
  }

  async decryptWithAd(ad, ciphertext) {
    if (!this.key) return ciphertext;
    const iv = this._nextIv();
    try {
      return new Uint8Array(await S.decrypt({ name: "AES-GCM", iv, additionalData: ad }, this.key, ciphertext));
    } catch {
      this.poisoned = true;
      throw new NoiseProtocolError("CipherState: decrypt failed");
    }
  }
}

class SymmetricState {
  async initialize() {
    const h = new Uint8Array(32);
    h.set(PROTOCOL_NAME);
    this.h = h; this.ck = h; this.cipher = new CipherState();
    await this.mixHash(EMPTY); // empty prologue
  }
  async mixHash(d) { this.h = await sha256(concat(this.h, d)); }
  async mixKey(ikm) {
    const [ck, k] = await hkdf2(this.ck, ikm);
    this.ck = ck;
    this.cipher = new CipherState();
    await this.cipher.initializeKey(k);
  }
  async encryptAndHash(p) { const c = await this.cipher.encryptWithAd(this.h, p); await this.mixHash(c); return c; }
  async decryptAndHash(c) { const p = await this.cipher.decryptWithAd(this.h, c); await this.mixHash(c); return p; }
  async split() {
    const [k1, k2] = await hkdf2(this.ck, EMPTY);
    this.ck = new Uint8Array(32); this.h = new Uint8Array(32);
    const c1 = new CipherState(); await c1.initializeKey(k1);
    const c2 = new CipherState(); await c2.initializeKey(k2);
    return [c1, c2];
  }
}

/**
 * Noise XX initiator (noise_xx.py NoiseXXInitiator). The Muse client sends
 * empty payloads; ``payload`` arguments exist for the SDK vectors.
 * ``keys`` = { e, s } fixed key pairs for tests; omitted, fresh ones are made.
 */
export class NoiseXXInitiator {
  constructor(keys = {}) { this.fixed = keys; this.ss = new SymmetricState(); this.phase = "created"; }

  async initialize() { await this.ss.initialize(); this.phase = "initialized"; }

  async writeMessage1(payload = EMPTY) {
    this._phase("initialized");
    this.e = this.fixed.e || await generateKeyPair();
    await this.ss.mixHash(this.e.publicRaw);
    const p = await this.ss.encryptAndHash(payload);
    this.phase = "msg1";
    return concat(this.e.publicRaw, p);
  }

  async readMessage2(msg) {
    this._phase("msg1");
    if (msg.length < MIN_MSG2_LEN) { this.phase = "dead"; throw new NoiseProtocolError(`NoiseXX: message 2 too short (${msg.length} < ${MIN_MSG2_LEN})`); }
    try {
      this.re = msg.slice(0, DH_LEN);
      await this.ss.mixHash(this.re);
      await this.ss.mixKey(await dh(this.e, this.re));
      this.rs = await this.ss.decryptAndHash(msg.slice(DH_LEN, DH_LEN * 2 + TAG_LEN));
      await this.ss.mixKey(await dh(this.e, this.rs));
      const payload = await this.ss.decryptAndHash(msg.slice(DH_LEN * 2 + TAG_LEN));
      this.phase = "msg2";
      return payload;
    } catch (e) { this.phase = "dead"; throw e; }
  }

  async writeMessage3(payload = EMPTY) {
    this._phase("msg2");
    try {
      this.s = this.fixed.s || await generateKeyPair();
      const encS = await this.ss.encryptAndHash(this.s.publicRaw);
      await this.ss.mixKey(await dh(this.s, this.re));
      const encP = await this.ss.encryptAndHash(payload);
      this.phase = "msg3";
      return concat(encS, encP);
    } catch (e) { this.phase = "dead"; throw e; }
  }

  /** [send, recv] cipher states. */
  async split() {
    this._phase("msg3");
    this.phase = "split";
    const r = await this.ss.split();
    this.e = this.s = this.re = this.rs = null;
    return r;
  }

  get handshakeHash() { return this.ss.h; }

  _phase(want) {
    if (this.phase === "dead") throw new NoiseProtocolError("NoiseXX: called on dead handshake");
    if (this.phase !== want) throw new NoiseProtocolError(`NoiseXX: wrong phase (expected ${want}, got ${this.phase})`);
  }
}

// --------------------------------------------------------------- transport --

/**
 * NoiseTransport (transport.py). Encryption methods return arrays of
 * ciphertext WebSocket messages; callers must send them in call order,
 * since each call takes its nonces when it is made.
 */
export class NoiseTransport {
  constructor(send, recv, { chunkId = null } = {}) {
    this.send = send; this.recv = recv;
    this.decoder = new NoiseFrameDecoder();
    this.nextStreamId = 1;
    this.dead = false;
    this.chunkId = chunkId; // tests only: fixed chunk ids
  }

  _alive() { if (this.dead) throw new NoiseProtocolError("NoiseTransport: dead after prior failure"); }

  /** { stream_id, frames: Promise<Uint8Array[]> } */
  httpRequest(verb, path, { body = EMPTY, service = "daemon", headers = [], endBody = true } = {}) {
    this._alive();
    const stream_id = this.nextStreamId++;
    const frame = { stream_id, kind: "request", value: { verb, path, headers, body, end_body: endBody } };
    return { stream_id, frames: this._encrypt(service, frame) };
  }

  bodyChunk(stream_id, data, { service = "daemon", endBody = false } = {}) {
    this._alive();
    return this._encrypt(service, { stream_id, kind: "body_chunk", value: { data, end_body: endBody } });
  }

  reset(stream_id, { service = "daemon", reason = "", code = ResetCode.CANCELLED } = {}) {
    this._alive();
    return this._encrypt(service, { stream_id, kind: "reset", value: { code, reason } });
  }

  _encrypt(service, frame) {
    try {
      const st = ServiceType[service];
      if (st === undefined) throw new NoiseProtocolError(`unknown noise service: ${service}`);
      const req = encodeServiceRequest(st, encodeServiceFrame(frame));
      const id = typeof this.chunkId === "function" ? this.chunkId() : this.chunkId;
      const pieces = encodeNoiseFrames(req, id);
      // Nonces are reserved now, synchronously, in order.
      return Promise.all(pieces.map((p) => this.send.encryptWithAd(EMPTY, p))).catch((e) => { this.dead = true; throw e; });
    } catch (e) { this.dead = true; return Promise.reject(e); }
  }

  /** Decrypt one WebSocket message; null while a chunked frame is incomplete. */
  async decryptFrame(ciphertext) {
    this._alive();
    try {
      const plain = await this.recv.decryptWithAd(EMPTY, ciphertext);
      const whole = this.decoder.decode(plain);
      if (whole === null) return null;
      const payload = decodeServiceResponse(whole);
      if (!payload.length) throw new NoiseProtocolError("empty ServiceResponse payload");
      const fr = decodeServiceFrame(payload);
      if (fr.kind === "request") throw new NoiseProtocolError("NoiseTransport: unexpected request frame from server");
      if (fr.kind === null) return null;
      return fr;
    } catch (e) { this.dead = true; throw e; }
  }
}
