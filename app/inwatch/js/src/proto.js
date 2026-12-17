// Copyright (c) Meta Platforms, Inc. and affiliates.
// Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
// Modified: ported from the Muse Gadgets SDK to JavaScript for this project (see THIRD_PARTY_NOTICES.md).
// Protobuf wire helpers without BigInt (QuickJS on the watch has none).
// Port of the Muse Gadgets SDK linux/src/musegadget/noise/_proto.py
// (Apache-2.0, Meta) with the same validation rules.
//
// 64-bit varints are handled as two unsigned 32-bit halves {hi, lo}.
// Numbers are used where they are exact (non-negative values < 2^53).

import { concat, utf8Encode, utf8Decode } from "./bytes.js";

export class ProtoError extends Error {}

export const WIRE_VARINT = 0;
export const WIRE_FIXED64 = 1;
export const WIRE_DELIMITED = 2;
export const WIRE_FIXED32 = 5;
const TWO32 = 4294967296;

export function validField(n) {
  return n !== 0 && n <= 536870911 && !(n >= 19000 && n <= 19999);
}

/** Varint bytes of the unsigned 64-bit value hi:lo. */
export function varint64(hi, lo) {
  const out = [];
  hi >>>= 0; lo >>>= 0;
  while (hi !== 0 || lo > 127) {
    out.push((lo & 0x7f) | 0x80);
    lo = ((lo >>> 7) | ((hi & 0x7f) << 25)) >>> 0;
    hi >>>= 7;
  }
  out.push(lo);
  return Uint8Array.from(out);
}

/** Varint of a non-negative safe integer. */
export function varint(n) {
  if (typeof n !== "number" || !Number.isInteger(n) || n < 0) throw new ProtoError("varint value must be non-negative");
  if (n > Number.MAX_SAFE_INTEGER) throw new ProtoError("varint value exceeds the exact range");
  return varint64(Math.floor(n / TWO32), n >>> 0);
}

/** {hi, lo} two's complement of a safe integer (negative values sign-extend to 64 bits). */
export function int64Parts(v) {
  if (typeof v === "object" && v !== null && "hi" in v) return { hi: v.hi >>> 0, lo: v.lo >>> 0 };
  if (typeof v !== "number" || !Number.isInteger(v) || Math.abs(v) > Number.MAX_SAFE_INTEGER) throw new ProtoError("int64 value out of range");
  if (v >= 0) return { hi: Math.floor(v / TWO32) >>> 0, lo: v >>> 0 };
  const a = -v;
  let lo = (a % TWO32) >>> 0, hi = Math.floor(a / TWO32) >>> 0;
  lo = (~lo + 1) >>> 0;
  hi = (~hi + (lo === 0 ? 1 : 0)) >>> 0;
  return { hi, lo };
}

export function key(field, wire) {
  if (!validField(field)) throw new ProtoError("invalid field number");
  return varint(field * 8 + wire);
}

export const varintField = (f, n) => concat(key(f, WIRE_VARINT), varint(n));
export function int64Field(f, v) {
  const p = int64Parts(v);
  return concat(key(f, WIRE_VARINT), varint64(p.hi, p.lo));
}
export function int32Field(f, v) {
  if (!Number.isInteger(v) || v < -2147483648 || v > 2147483647) throw new ProtoError("int32 value out of range");
  return int64Field(f, v);
}
export function uint32Field(f, v) {
  if (!Number.isInteger(v) || v < 0 || v > 0xffffffff) throw new ProtoError("uint32 value out of range");
  return varintField(f, v);
}
export const boolField = (f, v) => varintField(f, v ? 1 : 0);
export const delimitedField = (f, payload) => concat(key(f, WIRE_DELIMITED), varint(payload.length), payload);
export const stringField = (f, s) => delimitedField(f, utf8Encode(s));

/** Read a varint at off -> {hi, lo, off}. Same limits as the SDK (max 10 bytes, 64 bits). */
export function readVarint(data, off) {
  let lo = 0, hi = 0;
  for (let i = 0; i < 10; i++) {
    if (off >= data.length) throw new ProtoError("truncated varint");
    const b = data[off++];
    if (i === 9 && (b & 0xfe) !== 0) throw new ProtoError("malformed varint");
    const v = b & 0x7f;
    if (i < 4) lo |= v << (7 * i);
    else if (i === 4) { lo |= (v & 0x0f) << 28; hi |= v >>> 4; }
    else hi |= v << (7 * i - 32);
    if ((b & 0x80) === 0) return { hi: hi >>> 0, lo: lo >>> 0, off };
  }
  throw new ProtoError("malformed varint");
}

export const isZero = (v) => v.hi === 0 && v.lo === 0;
/** Unsigned value as a Number (exact below 2^53). */
export const toNumberU = (v) => v.hi * TWO32 + v.lo;
/** int64 interpretation as a Number (exact for |v| < 2^53). */
export function toNumberS(v) {
  if (v.hi & 0x80000000) {
    let lo = (~v.lo + 1) >>> 0;
    const hi = (~v.hi + (lo === 0 ? 1 : 0)) >>> 0;
    return -(hi * TWO32 + lo);
  }
  return v.hi * TWO32 + v.lo;
}
export function decInt32(v) {
  if (v.hi === 0 && v.lo <= 0x7fffffff) return v.lo;
  if (v.hi === 0xffffffff && v.lo >= 0x80000000) return v.lo - TWO32;
  throw new ProtoError("int32 value out of range");
}
export function decUint32(v) {
  if (v.hi !== 0) throw new ProtoError("uint32 value out of range");
  return v.lo;
}

export function readKey(data, off) {
  const k = readVarint(data, off);
  const wire = k.lo & 7;
  const field = k.hi * 536870912 + (k.lo >>> 3);
  if (!validField(field)) throw new ProtoError("invalid field number");
  if (wire !== WIRE_VARINT && wire !== WIRE_FIXED64 && wire !== WIRE_DELIMITED && wire !== WIRE_FIXED32) throw new ProtoError("invalid wire type");
  return { field, wire, off: k.off };
}

export function readDelimited(data, off) {
  const len = readVarint(data, off);
  off = len.off;
  if (len.hi !== 0 || len.lo > data.length || off + len.lo > data.length) throw new ProtoError("truncated delimited field");
  return { value: data.subarray(off, off + len.lo), off: off + len.lo };
}

export function skipField(data, off, wire) {
  if (wire === WIRE_VARINT) return readVarint(data, off).off;
  if (wire === WIRE_FIXED64) { if (off + 8 > data.length) throw new ProtoError("truncated fixed64 field"); return off + 8; }
  if (wire === WIRE_DELIMITED) return readDelimited(data, off).off;
  if (wire === WIRE_FIXED32) { if (off + 4 > data.length) throw new ProtoError("truncated fixed32 field"); return off + 4; }
  throw new ProtoError("invalid wire type");
}

export function decString(raw) {
  try { return utf8Decode(raw, true); } catch (e) { throw new ProtoError("invalid utf-8 string"); }
}

export function expectWire(actual, expected, what) {
  if (actual !== expected) throw new ProtoError(`${what} wrong wire type`);
}
