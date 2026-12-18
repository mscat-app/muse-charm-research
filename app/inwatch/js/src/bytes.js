// Byte helpers for a QuickJS 2021 watch runtime: no TextEncoder, no atob/btoa,
// no Buffer, no BigInt. Everything is Uint8Array.

export const EMPTY = new Uint8Array(0);

export function concat(...parts) {
  let n = 0;
  for (const p of parts) n += p.length;
  const out = new Uint8Array(n);
  let i = 0;
  for (const p of parts) { out.set(p, i); i += p.length; }
  return out;
}

export function concatList(parts) { return concat(...parts); }

export function equal(a, b) {
  if (a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a[i] ^ b[i];
  return d === 0;
}

const HEX = "0123456789abcdef";
export function toHex(b) {
  let s = "";
  for (let i = 0; i < b.length; i++) s += HEX.charAt(b[i] >>> 4) + HEX.charAt(b[i] & 15);
  return s;
}
export function fromHex(h) {
  const o = new Uint8Array(h.length >>> 1);
  for (let i = 0; i < o.length; i++) o[i] = parseInt(h.substr(2 * i, 2), 16);
  return o;
}

/** UTF-8 encode a JS string (lone surrogates become U+FFFD, like TextEncoder). */
export function utf8Encode(s) {
  // Writes straight into a Uint8Array: a plain JS array costs 8-16 bytes per byte on QuickJS, which a
  // voice note (a ~130 KB JSON body) cannot afford on the watch's 768 KB JS heap.
  const n = s.length;
  let ascii = true;
  for (let i = 0; i < n; i++) if (s.charCodeAt(i) >= 0x80) { ascii = false; break; }
  if (ascii) {
    const out = new Uint8Array(n);
    for (let i = 0; i < n; i++) out[i] = s.charCodeAt(i);
    return out;
  }
  const out = new Uint8Array(utf8Length(s) + 4);
  let o = 0;
  for (let i = 0; i < n; i++) {
    let c = s.charCodeAt(i);
    if (c >= 0xd800 && c < 0xe000) {
      const c2 = i + 1 < n ? s.charCodeAt(i + 1) : 0;
      if (c < 0xdc00 && c2 >= 0xdc00 && c2 < 0xe000) { c = 0x10000 + ((c - 0xd800) << 10) + (c2 - 0xdc00); i++; }
      else c = 0xfffd;
    }
    if (c < 0x80) out[o++] = c;
    else if (c < 0x800) { out[o++] = 0xc0 | (c >> 6); out[o++] = 0x80 | (c & 63); }
    else if (c < 0x10000) { out[o++] = 0xe0 | (c >> 12); out[o++] = 0x80 | ((c >> 6) & 63); out[o++] = 0x80 | (c & 63); }
    else { out[o++] = 0xf0 | (c >> 18); out[o++] = 0x80 | ((c >> 12) & 63); out[o++] = 0x80 | ((c >> 6) & 63); out[o++] = 0x80 | (c & 63); }
  }
  return o === out.length ? out : out.slice(0, o);
}

export function utf8Length(s) {
  let n = 0;
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i);
    if (c < 0x80) n += 1;
    else if (c < 0x800) n += 2;
    else if (c >= 0xd800 && c < 0xdc00 && i + 1 < s.length && (s.charCodeAt(i + 1) & 0xfc00) === 0xdc00) { n += 4; i++; }
    else n += 3;
  }
  return n;
}

export class Utf8Error extends Error {}

/**
 * UTF-8 decode. fatal=true throws Utf8Error on malformed input (like
 * TextDecoder("utf-8", {fatal: true})); otherwise bad sequences become U+FFFD.
 */
export function utf8Decode(b, fatal = false) {
  let s = "";
  const n = b.length;
  let i = 0;
  const bad = () => { if (fatal) throw new Utf8Error("invalid utf-8"); s += "�"; };
  let chunk = [];
  const flush = () => { if (chunk.length) { s += String.fromCharCode.apply(null, chunk); chunk = []; } };
  while (i < n) {
    const c = b[i];
    if (c < 0x80) { chunk.push(c); i++; if (chunk.length > 4096) flush(); continue; }
    let need, cp, min;
    if (c >= 0xc2 && c <= 0xdf) { need = 1; cp = c & 0x1f; min = 0x80; }
    else if (c >= 0xe0 && c <= 0xef) { need = 2; cp = c & 0x0f; min = 0x800; }
    else if (c >= 0xf0 && c <= 0xf4) { need = 3; cp = c & 0x07; min = 0x10000; }
    else { flush(); bad(); i++; continue; }
    let ok = true;
    for (let k = 1; k <= need; k++) {
      const cc = b[i + k];
      if (cc === undefined || (cc & 0xc0) !== 0x80) { ok = false; break; }
      cp = (cp << 6) | (cc & 0x3f);
    }
    if (!ok || cp < min || cp > 0x10ffff || (cp >= 0xd800 && cp < 0xe000)) { flush(); bad(); i++; continue; }
    i += need + 1;
    if (cp >= 0x10000) { cp -= 0x10000; chunk.push(0xd800 + (cp >> 10), 0xdc00 + (cp & 1023)); }
    else chunk.push(cp);
    if (chunk.length > 4096) flush();
  }
  flush();
  return s;
}

const B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
export function b64Encode(b) {
  const parts = [];
  let s = "";
  let i;
  for (i = 0; i + 2 < b.length; i += 3) {
    const n = (b[i] << 16) | (b[i + 1] << 8) | b[i + 2];
    s += B64.charAt(n >> 18) + B64.charAt((n >> 12) & 63) + B64.charAt((n >> 6) & 63) + B64.charAt(n & 63);
    if (s.length >= 8192) { parts.push(s); s = ""; }
  }
  if (i < b.length) {
    let n = b[i] << 16;
    if (i + 1 < b.length) n |= b[i + 1] << 8;
    s += B64.charAt(n >> 18) + B64.charAt((n >> 12) & 63) + (i + 1 < b.length ? B64.charAt((n >> 6) & 63) : "=") + "=";
  }
  parts.push(s);
  return parts.join("");
}

let B64R = null;
/** Strict base64 (RFC 4648, "=" padding optional) -> Uint8Array; null when the text is not base64. */
export function b64Decode(s) {
  if (!B64R) { B64R = new Int16Array(128).fill(-1); for (let i = 0; i < 64; i++) B64R[B64.charCodeAt(i)] = i; }
  let n = s.length;
  while (n > 0 && s.charCodeAt(n - 1) === 61) n--;   // "="
  if (s.length - n > 2 || n % 4 === 1) return null;
  const out = new Uint8Array((n * 3) >> 2);
  let o = 0, acc = 0, bits = 0;
  for (let i = 0; i < n; i++) {
    const c = s.charCodeAt(i), v = c < 128 ? B64R[c] : -1;
    if (v < 0) return null;
    acc = ((acc << 6) | v) & 0xffffff; bits += 6;
    if (bits >= 8) { bits -= 8; out[o++] = (acc >> bits) & 255; }
  }
  return o === out.length ? out : out.subarray(0, o);
}

/**
 * JSON bytes of obj (pyJson, ASCII) with the string value `marker` replaced by the base64 of `data`,
 * written straight into one Uint8Array: no base64 string and no JSON copy of it (the watch's JS heap
 * is 768 KB, and a voice note's base64 alone is ~130 KB).
 */
export function pyJsonWithB64(obj, marker, data) {
  const j = pyJson(obj), q = JSON.stringify(marker), at = j.indexOf(q);
  if (at < 0 || j.indexOf(q, at + 1) >= 0) throw new Error("pyJsonWithB64: marker must occur exactly once");
  const pre = j.slice(0, at + 1), post = j.slice(at + q.length - 1);
  const n = data.length, bl = 4 * Math.ceil(n / 3);
  const out = new Uint8Array(pre.length + bl + post.length);
  for (let i = 0; i < pre.length; i++) out[i] = pre.charCodeAt(i);
  let o = pre.length, i = 0;
  for (; i + 2 < n; i += 3) {
    const v = (data[i] << 16) | (data[i + 1] << 8) | data[i + 2];
    out[o++] = B64.charCodeAt(v >> 18); out[o++] = B64.charCodeAt((v >> 12) & 63);
    out[o++] = B64.charCodeAt((v >> 6) & 63); out[o++] = B64.charCodeAt(v & 63);
  }
  if (i < n) {
    const v = (data[i] << 16) | (i + 1 < n ? data[i + 1] << 8 : 0);
    out[o++] = B64.charCodeAt(v >> 18); out[o++] = B64.charCodeAt((v >> 12) & 63);
    out[o++] = i + 1 < n ? B64.charCodeAt((v >> 6) & 63) : 61; out[o++] = 61;
  }
  for (let k = 0; k < post.length; k++) out[o++] = post.charCodeAt(k);
  return out;
}

/**
 * The same bytes as pyJsonWithB64(obj, marker, data), made a piece at a time: returns
 * { length, next() } where next() gives the next Uint8Array of at most partBytes (every piece but
 * the last is exactly partBytes) and null once all `length` bytes are out. Only one piece lives at a
 * time, so a 5 s voice note (80 KB WAV) no longer needs a ~107 KB body next to it on the watch's
 * 768 KB JS heap (G12 2026-12-13: the app died right after the first chunk of a long voice note).
 */
export function pyJsonB64Parts(obj, marker, data, partBytes) {
  const j = pyJson(obj), q = JSON.stringify(marker), at = j.indexOf(q);
  if (at < 0 || j.indexOf(q, at + 1) >= 0) throw new Error("pyJsonB64Parts: marker must occur exactly once");
  if (!(partBytes >= 4)) throw new Error("pyJsonB64Parts: partBytes must be at least 4");
  const pre = j.slice(0, at + 1), post = j.slice(at + q.length - 1);
  const n = data.length, length = pre.length + 4 * Math.ceil(n / 3) + post.length;
  let seg = 0, i = 0, sent = 0;
  const quad = new Uint8Array(4);
  let qp = 4;
  function next() {
    if (sent >= length) return null;
    const out = new Uint8Array(Math.min(partBytes, length - sent));
    let o = 0;
    while (o < out.length) {
      if (seg === 0) {
        if (i < pre.length) { out[o++] = pre.charCodeAt(i++); continue; }
        seg = 1; i = 0;
      }
      if (seg === 1) {
        if (qp < 4) { out[o++] = quad[qp++]; continue; }
        if (i + 2 < n) {
          const v = (data[i] << 16) | (data[i + 1] << 8) | data[i + 2];
          quad[0] = B64.charCodeAt(v >> 18); quad[1] = B64.charCodeAt((v >> 12) & 63);
          quad[2] = B64.charCodeAt((v >> 6) & 63); quad[3] = B64.charCodeAt(v & 63);
          i += 3; qp = 0; continue;
        }
        if (i < n) {
          const v = (data[i] << 16) | (i + 1 < n ? data[i + 1] << 8 : 0);
          quad[0] = B64.charCodeAt(v >> 18); quad[1] = B64.charCodeAt((v >> 12) & 63);
          quad[2] = i + 1 < n ? B64.charCodeAt((v >> 6) & 63) : 61; quad[3] = 61;
          i = n; qp = 0; continue;
        }
        seg = 2; i = 0;
      }
      out[o++] = post.charCodeAt(i++);
    }
    sent += out.length;
    return out;
  }
  return { length, next };
}

/** Read a little-endian u32. */
export function readU32LE(b, off) {
  return (b[off] | (b[off + 1] << 8) | (b[off + 2] << 16) | (b[off + 3] << 24)) >>> 0;
}

/** An ArrayBuffer holding exactly the bytes of a view (native APIs ignore offsets). */
export function toArrayBuffer(u8) {
  if (u8 instanceof ArrayBuffer) return u8;
  if (u8.byteOffset === 0 && u8.byteLength === u8.buffer.byteLength && u8.buffer instanceof ArrayBuffer) return u8.buffer;
  return u8.slice().buffer;
}

/** A Uint8Array copy of ArrayBuffer / SharedArrayBuffer / typed array data. */
export function toU8(data) {
  if (data instanceof Uint8Array) return data;
  if (ArrayBuffer.isView(data)) return new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
  return new Uint8Array(data);
}

/** JSON as Python's json.dumps(obj, separators=(",", ":")) writes it (ensure_ascii). */
export function pyJson(obj) {
  return JSON.stringify(obj).replace(/[\u0080-￿]/g, (c) => "\\u" + ("000" + c.charCodeAt(0).toString(16)).slice(-4));
}
