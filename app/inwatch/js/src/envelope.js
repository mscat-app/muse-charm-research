// Copyright (c) Meta Platforms, Inc. and affiliates.
// Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
// Modified: ported from the Muse Gadgets SDK to JavaScript for this project (see THIRD_PARTY_NOTICES.md).
// ServiceRequest / ServiceResponse / ServiceFrame envelopes.
// Port of the Muse Gadgets SDK linux/src/musegadget/noise/envelope.py
// (Apache-2.0, Meta), via the cloud relay's noise.js, without BigInt.
//
// frame = { stream_id: number, kind: "request"|"response"|"body_chunk"|"reset"|null, value }

import { concat, EMPTY } from "./bytes.js";
import {
  ProtoError, WIRE_VARINT, WIRE_DELIMITED, readKey, readVarint, readDelimited, skipField, decString, expectWire,
  varintField, int64Field, int32Field, boolField, delimitedField, stringField, decInt32, toNumberS, isZero,
} from "./proto.js";

export const ServiceType = { daemon: 0, sentinel: 1, vault: 2, authd: 3, gadget: 6 };
const SERVICE_TYPES = [0, 1, 2, 3, 6];
export const ResetCode = { CODE_UNSPECIFIED: 0, CANCELLED: 1, TIMEOUT: 2, PROTOCOL_ERROR: 3, REFUSED_STREAM: 4, INTERNAL_ERROR: 5, SERVICE_UNAVAILABLE: 6 };
const RESET_CODES = [0, 1, 2, 3, 4, 5, 6];

function encodeHeader(h) {
  const parts = [];
  if (h.key) parts.push(stringField(1, h.key));
  if (h.value) parts.push(stringField(2, h.value));
  return concat(...parts);
}

function decodeHeader(data) {
  let k = "", v = "", off = 0;
  while (off < data.length) {
    const t = readKey(data, off); off = t.off;
    if (t.field === 1) { expectWire(t.wire, WIRE_DELIMITED, "Header.key"); const r = readDelimited(data, off); off = r.off; k = decString(r.value); }
    else if (t.field === 2) { expectWire(t.wire, WIRE_DELIMITED, "Header.value"); const r = readDelimited(data, off); off = r.off; v = decString(r.value); }
    else off = skipField(data, off, t.wire);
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
  const r = { verb: "", path: "", headers: [], body: EMPTY, end_body: false };
  let off = 0;
  while (off < data.length) {
    const t = readKey(data, off); off = t.off;
    if (t.field === 1) { expectWire(t.wire, WIRE_DELIMITED, "ApplicationRequest.verb"); const d = readDelimited(data, off); off = d.off; r.verb = decString(d.value); }
    else if (t.field === 2) { expectWire(t.wire, WIRE_DELIMITED, "ApplicationRequest.path"); const d = readDelimited(data, off); off = d.off; r.path = decString(d.value); }
    else if (t.field === 3) { expectWire(t.wire, WIRE_DELIMITED, "ApplicationRequest.headers"); const d = readDelimited(data, off); off = d.off; r.headers.push(decodeHeader(d.value)); }
    else if (t.field === 4) { expectWire(t.wire, WIRE_DELIMITED, "ApplicationRequest.body"); const d = readDelimited(data, off); off = d.off; r.body = d.value; }
    else if (t.field === 5) { expectWire(t.wire, WIRE_VARINT, "ApplicationRequest.end_body"); const v = readVarint(data, off); off = v.off; r.end_body = !isZero(v); }
    else off = skipField(data, off, t.wire);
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
  const r = { status: 0, headers: [], body: EMPTY, end_body: false };
  let off = 0;
  while (off < data.length) {
    const t = readKey(data, off); off = t.off;
    if (t.field === 1) { expectWire(t.wire, WIRE_VARINT, "ApplicationResponse.status"); const v = readVarint(data, off); off = v.off; r.status = decInt32(v); }
    else if (t.field === 2) { expectWire(t.wire, WIRE_DELIMITED, "ApplicationResponse.headers"); const d = readDelimited(data, off); off = d.off; r.headers.push(decodeHeader(d.value)); }
    else if (t.field === 3) { expectWire(t.wire, WIRE_DELIMITED, "ApplicationResponse.body"); const d = readDelimited(data, off); off = d.off; r.body = d.value; }
    else if (t.field === 4) { expectWire(t.wire, WIRE_VARINT, "ApplicationResponse.end_body"); const v = readVarint(data, off); off = v.off; r.end_body = !isZero(v); }
    else off = skipField(data, off, t.wire);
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
  const c = { data: EMPTY, end_body: false };
  let off = 0;
  while (off < data.length) {
    const t = readKey(data, off); off = t.off;
    if (t.field === 1) { expectWire(t.wire, WIRE_DELIMITED, "BodyChunk.data"); const d = readDelimited(data, off); off = d.off; c.data = d.value; }
    else if (t.field === 2) { expectWire(t.wire, WIRE_VARINT, "BodyChunk.end_body"); const v = readVarint(data, off); off = v.off; c.end_body = !isZero(v); }
    else off = skipField(data, off, t.wire);
  }
  return c;
}

export function encodeReset(r) {
  const code = r.code == null ? 0 : r.code;
  if (RESET_CODES.indexOf(code) < 0) throw new ProtoError("unknown reset code");
  const parts = [];
  if (code !== 0) parts.push(int32Field(1, code));
  if (r.reason) parts.push(stringField(2, r.reason));
  return concat(...parts);
}

export function decodeReset(data) {
  const r = { code: 0, reason: "" };
  let off = 0;
  while (off < data.length) {
    const t = readKey(data, off); off = t.off;
    if (t.field === 1) {
      expectWire(t.wire, WIRE_VARINT, "Reset.code");
      const v = readVarint(data, off); off = v.off;
      const code = decInt32(v);
      if (RESET_CODES.indexOf(code) < 0) throw new ProtoError("unknown reset code");
      r.code = code;
    } else if (t.field === 2) { expectWire(t.wire, WIRE_DELIMITED, "Reset.reason"); const d = readDelimited(data, off); off = d.off; r.reason = decString(d.value); }
    else off = skipField(data, off, t.wire);
  }
  return r;
}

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
  let off = 0;
  while (off < data.length) {
    const t = readKey(data, off); off = t.off;
    if (t.field === 1) { expectWire(t.wire, WIRE_VARINT, "ServiceFrame.stream_id"); const v = readVarint(data, off); off = v.off; fr.stream_id = toNumberS(v); }
    else if (t.field >= 2 && t.field <= 5) {
      const names = [null, null, "request", "response", "body_chunk", "reset"];
      expectWire(t.wire, WIRE_DELIMITED, "ServiceFrame." + names[t.field]);
      const d = readDelimited(data, off); off = d.off;
      fr.kind = names[t.field];
      fr.value = t.field === 2 ? decodeApplicationRequest(d.value)
        : t.field === 3 ? decodeApplicationResponse(d.value)
          : t.field === 4 ? decodeBodyChunk(d.value) : decodeReset(d.value);
    } else off = skipField(data, off, t.wire);
  }
  return fr;
}

export function encodeServiceRequest(service, payload) {
  if (SERVICE_TYPES.indexOf(service) < 0) throw new ProtoError("unknown service type");
  const parts = [];
  if (service !== 0) parts.push(varintField(1, service));
  if (payload.length) parts.push(delimitedField(2, payload));
  return concat(...parts);
}

export function decodeServiceRequest(data) {
  const r = { service: 0, payload: EMPTY };
  let off = 0;
  while (off < data.length) {
    const t = readKey(data, off); off = t.off;
    if (t.field === 1) {
      expectWire(t.wire, WIRE_VARINT, "ServiceRequest.service");
      const v = readVarint(data, off); off = v.off;
      if (v.hi !== 0 || SERVICE_TYPES.indexOf(v.lo) < 0) throw new ProtoError("unknown service type");
      r.service = v.lo;
    } else if (t.field === 2) { expectWire(t.wire, WIRE_DELIMITED, "ServiceRequest.payload"); const d = readDelimited(data, off); off = d.off; r.payload = d.value; }
    else off = skipField(data, off, t.wire);
  }
  return r;
}

export function encodeServiceResponse(payload) {
  return payload.length ? delimitedField(1, payload) : EMPTY;
}

export function decodeServiceResponse(data) {
  let payload = EMPTY, off = 0;
  while (off < data.length) {
    const t = readKey(data, off); off = t.off;
    if (t.field === 1) { expectWire(t.wire, WIRE_DELIMITED, "ServiceResponse.payload"); const d = readDelimited(data, off); off = d.off; payload = d.value; }
    else off = skipField(data, off, t.wire);
  }
  return payload;
}
