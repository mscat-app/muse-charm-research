// Copyright (c) Meta Platforms, Inc. and affiliates.
// Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
// Modified: ported from the Muse Gadgets SDK to JavaScript for this project (see THIRD_PARTY_NOTICES.md).
// NoiseTransportFrame chunking and reassembly.
// Port of the Muse Gadgets SDK linux/src/musegadget/noise/framing.py
// (Apache-2.0, Meta), via the cloud relay's noise.js, without BigInt:
// chunk ids (int64) are {hi, lo} pairs of unsigned 32-bit halves.

import { concat, EMPTY } from "./bytes.js";
import {
  WIRE_VARINT, WIRE_DELIMITED, readKey, readVarint, readDelimited, skipField, expectWire,
  int64Field, uint32Field, delimitedField, int64Parts, decUint32,
} from "./proto.js";

export const MAX_CHUNK_PAYLOAD = 65489;
export const MAX_TOTAL_CHUNKS = 256;
const MAX_PENDING_ASSEMBLIES = 16;
const MAX_ASSEMBLY_BYTES = 16 * 1024 * 1024;
const ASSEMBLY_TTL_MS = 60000;

export const chunkKey = (id) => `${id.hi >>> 0}:${id.lo >>> 0}`;

/** chunk_id: {hi, lo} or a safe integer. */
export function encodeNoiseFrame({ chunk_id = 0, chunk_index = 0, total_chunks = 1, payload = EMPTY }) {
  const id = int64Parts(chunk_id);
  const parts = [];
  if (id.hi !== 0 || id.lo !== 0) parts.push(int64Field(1, id));
  if (chunk_index !== 0) parts.push(uint32Field(2, chunk_index));
  if (total_chunks !== 0) parts.push(uint32Field(3, total_chunks));
  if (payload.length) parts.push(delimitedField(4, payload));
  return concat(...parts);
}

export function decodeNoiseFrame(data) {
  const fr = { chunk_id: { hi: 0, lo: 0 }, chunk_index: 0, total_chunks: 1, payload: EMPTY };
  let off = 0;
  while (off < data.length) {
    const t = readKey(data, off); off = t.off;
    if (t.field === 1) { expectWire(t.wire, WIRE_VARINT, "NoiseTransportFrame.chunk_id"); const v = readVarint(data, off); off = v.off; fr.chunk_id = { hi: v.hi, lo: v.lo }; }
    else if (t.field === 2) { expectWire(t.wire, WIRE_VARINT, "NoiseTransportFrame.chunk_index"); const v = readVarint(data, off); off = v.off; fr.chunk_index = decUint32(v); }
    else if (t.field === 3) { expectWire(t.wire, WIRE_VARINT, "NoiseTransportFrame.total_chunks"); const v = readVarint(data, off); off = v.off; fr.total_chunks = decUint32(v); }
    else if (t.field === 4) { expectWire(t.wire, WIRE_DELIMITED, "NoiseTransportFrame.payload"); const d = readDelimited(data, off); off = d.off; fr.payload = d.value; }
    else off = skipField(data, off, t.wire);
  }
  return fr;
}

/** A random int64 chunk id {hi, lo} from a randomBytes source. */
export function randomChunkId(rng) {
  const b = rng.randomBytes(8);
  return { hi: ((b[0] << 24) | (b[1] << 16) | (b[2] << 8) | b[3]) >>> 0, lo: ((b[4] << 24) | (b[5] << 16) | (b[6] << 8) | b[7]) >>> 0 };
}

/** Split data into NoiseTransportFrame encodings (framing.encode_noise_frames). */
export function encodeNoiseFrames(data, chunkId) {
  const id = int64Parts(chunkId);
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

  /** Returns the reassembled payload, or null while chunks are missing. */
  decode(bytes) {
    if (this.poisoned) throw new Error("NoiseFrameDecoder: poisoned after prior failure");
    try {
      const fr = decodeNoiseFrame(bytes);
      if (fr.total_chunks < 1 || fr.total_chunks > MAX_TOTAL_CHUNKS) throw new Error(`invalid totalChunks: ${fr.total_chunks}`);
      if (fr.chunk_index < 0 || fr.chunk_index >= fr.total_chunks) throw new Error("chunkIndex out of range");
      if (fr.payload.length > MAX_CHUNK_PAYLOAD) throw new Error("payload too large for noise frame");
      const now = this.now();
      for (const [id, a] of this.pending) if (now - a.created > ASSEMBLY_TTL_MS) this.pending.delete(id);
      const k = chunkKey(fr.chunk_id);
      let a = this.pending.get(k);
      if (!a) {
        if (this.pending.size >= MAX_PENDING_ASSEMBLIES) throw new Error("too many pending noise frame assemblies");
        a = { chunks: new Map(), total: fr.total_chunks, bytes: 0, created: now };
        this.pending.set(k, a);
      }
      if (a.total !== fr.total_chunks) { this.pending.delete(k); throw new Error("inconsistent totalChunks for chunkId"); }
      if (a.chunks.has(fr.chunk_index)) { this.pending.delete(k); throw new Error(`duplicate chunkIndex ${fr.chunk_index}`); }
      a.bytes += fr.payload.length;
      if (a.bytes > MAX_ASSEMBLY_BYTES) { this.pending.delete(k); throw new Error("assembly exceeded byte budget"); }
      a.chunks.set(fr.chunk_index, fr.payload);
      if (a.chunks.size < a.total) return null;
      this.pending.delete(k);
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
