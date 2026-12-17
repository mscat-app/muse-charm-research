// Small audio helpers: MP3 duration from frame headers, WAV wrapping, sniffing.
// Copied unchanged from the cloud relay (muse-app/cloud/src/audio.js).

const BITRATES = {
  // [version][layer] -> kbps table, index 1..14
  1: { 1: [0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448],
       2: [0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384],
       3: [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320] },
  2: { 1: [0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256],
       2: [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160],
       3: [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160] },
};
const RATES = { 1: [44100, 48000, 32000], 2: [22050, 24000, 16000], 25: [11025, 12000, 8000] };

function id3Size(b, i) {
  if (b[i] !== 0x49 || b[i + 1] !== 0x44 || b[i + 2] !== 0x33 || i + 10 > b.length) return 0;
  const size = ((b[i + 6] & 0x7f) << 21) | ((b[i + 7] & 0x7f) << 14) | ((b[i + 8] & 0x7f) << 7) | (b[i + 9] & 0x7f);
  return 10 + size + (b[i + 5] & 0x10 ? 10 : 0);
}

function frameAt(b, i) {
  if (i + 4 > b.length || b[i] !== 0xff || (b[i + 1] & 0xe0) !== 0xe0) return null;
  const v = (b[i + 1] >> 3) & 3, l = (b[i + 1] >> 1) & 3;
  const bi = b[i + 2] >> 4, si = (b[i + 2] >> 2) & 3, pad = (b[i + 2] >> 1) & 1;
  if (v === 1 || l === 0 || bi === 0 || bi === 15 || si === 3) return null;
  const version = v === 3 ? 1 : v === 2 ? 2 : 25;
  const layer = 4 - l;
  const kbps = BITRATES[version === 1 ? 1 : 2][layer][bi];
  const rate = RATES[version][si];
  let len, samples;
  if (layer === 1) { len = (Math.floor((12 * kbps * 1000) / rate) + pad) * 4; samples = 384; }
  else if (layer === 2) { len = Math.floor((144 * kbps * 1000) / rate) + pad; samples = 1152; }
  else {
    const k = version === 1 ? 144 : 72;
    len = Math.floor((k * kbps * 1000) / rate) + pad; samples = version === 1 ? 1152 : 576;
  }
  return { len, samples, rate };
}

/** Duration in ms, summing MPEG audio frames (skips ID3 tags and junk). */
export function mp3DurationMs(b) {
  let i = 0, seconds = 0, frames = 0;
  while (i + 4 <= b.length) {
    const tag = id3Size(b, i);
    if (tag) { i += tag; continue; }
    const f = frameAt(b, i);
    // Accept a frame when the next one (or the end) follows it, to avoid false syncs.
    if (f && f.len > 4 && (i + f.len === b.length || i + f.len + 4 > b.length || frameAt(b, i + f.len) || id3Size(b, i + f.len))) {
      seconds += f.samples / f.rate; frames++; i += f.len;
    } else i++;
  }
  return { ms: Math.round(seconds * 1000), frames };
}

/**
 * Where to cut a growing MP3 so the first piece holds only whole frames: { cut, ms } with `cut` the
 * byte just past the last whole frame (an ID3 tag at the start stays in) and `ms` its play time.
 * The last frame is kept back unless `final`, as more bytes may still change what follows it.
 */
export function mp3Cut(b, final = false) {
  let i = 0, seconds = 0, cut = 0, cutS = 0;
  while (i + 4 <= b.length) {
    const tag = id3Size(b, i);
    if (tag) { if (i + tag > b.length) break; i += tag; cut = i; continue; }
    const f = frameAt(b, i);
    if (f && f.len > 4 && i + f.len <= b.length && (i + f.len + 4 <= b.length ? (frameAt(b, i + f.len) || id3Size(b, i + f.len)) : final)) {
      seconds += f.samples / f.rate; i += f.len; cut = i; cutS = seconds;
    } else if (f && f.len > 4 && i + f.len > b.length) break;
    else i++;
  }
  if (final) cut = b.length;
  return { cut, ms: Math.round(cutS * 1000) };
}

export function isMp3(b) {
  if (b.length < 4) return false;
  const tag = id3Size(b, 0);
  return !!tag || !!frameAt(b, 0);
}

export const isWav = (b) => b.length >= 12 && String.fromCharCode(...b.subarray(0, 4)) === "RIFF" && String.fromCharCode(...b.subarray(8, 12)) === "WAVE";

/** Wrap raw little-endian PCM in a WAV header. */
export function wavFromPcm(pcm, { rate = 16000, channels = 1, bits = 16 } = {}) {
  const out = new Uint8Array(44 + pcm.length);
  const dv = new DataView(out.buffer);
  const w = (o, s) => { for (let k = 0; k < 4; k++) out[o + k] = s.charCodeAt(k); };
  w(0, "RIFF"); dv.setUint32(4, 36 + pcm.length, true); w(8, "WAVE");
  w(12, "fmt "); dv.setUint32(16, 16, true); dv.setUint16(20, 1, true); dv.setUint16(22, channels, true);
  dv.setUint32(24, rate, true); dv.setUint32(28, (rate * channels * bits) / 8, true);
  dv.setUint16(32, (channels * bits) / 8, true); dv.setUint16(34, bits, true);
  w(36, "data"); dv.setUint32(40, pcm.length, true);
  out.set(pcm, 44);
  return out;
}

/** audio/L16 is big-endian by RFC 2586; WAV wants little-endian. */
export function l16ToLittleEndian(b) {
  const out = new Uint8Array(b.length - (b.length % 2));
  for (let i = 0; i < out.length; i += 2) { out[i] = b[i + 1]; out[i + 1] = b[i]; }
  return out;
}
