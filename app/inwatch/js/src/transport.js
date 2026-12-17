// Copyright (c) Meta Platforms, Inc. and affiliates.
// Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
// Modified: ported from the Muse Gadgets SDK to JavaScript for this project (see THIRD_PARTY_NOTICES.md).
// NoiseTransport: HTTP-like streams inside the Noise session.
// Port of the Muse Gadgets SDK linux/src/musegadget/noise/transport.py
// (Apache-2.0, Meta), via the cloud relay's noise.js. Encryption here is
// synchronous, so every call takes its nonces at once and in call order;
// callers must send the returned WebSocket messages in that order.

import { EMPTY } from "./bytes.js";
import { NoiseProtocolError } from "./noise.js";
import { ServiceType, ResetCode, encodeServiceFrame, encodeServiceRequest, decodeServiceResponse, decodeServiceFrame } from "./envelope.js";
import { encodeNoiseFrames, NoiseFrameDecoder, randomChunkId } from "./framing.js";

export class NoiseTransport {
  /**
   * send/recv: CipherStates from the handshake split.
   * opts.chunkId: () => {hi, lo} | number  (tests: fixed chunk ids); default random.
   * opts.rng:     randomBytes source for random chunk ids.
   */
  constructor(send, recv, { chunkId = null, rng = null } = {}) {
    this.send = send; this.recv = recv;
    this.decoder = new NoiseFrameDecoder();
    this.nextStreamId = 1;
    this.dead = false;
    this.chunkId = chunkId || (() => randomChunkId(rng));
  }

  _alive() { if (this.dead) throw new NoiseProtocolError("NoiseTransport: dead after prior failure"); }

  /** -> { stream_id, frames: Uint8Array[] } */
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
      const pieces = encodeNoiseFrames(req, this.chunkId());
      return pieces.map((p) => this.send.encryptWithAd(EMPTY, p));
    } catch (e) { this.dead = true; throw e; }
  }

  /** Decrypt one WebSocket message; null while a chunked frame is incomplete. */
  decryptFrame(ciphertext) {
    this._alive();
    try {
      const plain = this.recv.decryptWithAd(EMPTY, ciphertext);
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
