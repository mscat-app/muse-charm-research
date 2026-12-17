// Copyright (c) Meta Platforms, Inc. and affiliates.
// Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
// Modified: ported from the Muse Gadgets SDK to JavaScript for this project (see THIRD_PARTY_NOTICES.md).
// Noise_XX_25519_AESGCM_SHA256, initiator side, on a crypto provider.
// Port of the Muse Gadgets SDK linux/src/musegadget/noise/noise_xx.py
// (Apache-2.0, Meta) with the same rejections (low-order keys, all-zero DH,
// nonce limit 2^53-1, poisoning after a failure).

import { concat, equal, fromHex, utf8Encode, EMPTY } from "./bytes.js";
import { hkdf2 } from "./crypto_provider.js";

export class NoiseProtocolError extends Error {}

export const PROTOCOL_NAME = "Noise_XX_25519_AESGCM_SHA256";
const DH_LEN = 32, TAG_LEN = 16;
const MIN_MSG2_LEN = DH_LEN + (DH_LEN + TAG_LEN) + TAG_LEN;
const MAX_SAFE_NONCE = 9007199254740991;
const LOW_ORDER = [
  "0000000000000000000000000000000000000000000000000000000000000000",
  "0100000000000000000000000000000000000000000000000000000000000000",
  "e0eb7a7c3b41b8ae1656e3faf19fc46ada098deb9c32b1fd866205165f49b800",
  "5f9c95bca3508c24b1d0b1559c83ef5b04445cc4581c8e86d8224eddd09f1157",
  "ecffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
  "edffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
  "eeffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f",
].map(fromHex);
const ZERO32 = new Uint8Array(32);

export async function dh(provider, priv, pub) {
  if (pub.length !== DH_LEN) throw new NoiseProtocolError("x25519: invalid public key length");
  for (const lo of LOW_ORDER) if (equal(pub, lo)) throw new NoiseProtocolError("x25519: rejected low-order public key");
  const shared = await provider.x25519(priv, pub);
  if (equal(shared, ZERO32)) throw new NoiseProtocolError("x25519: DH produced all-zeros output");
  return shared;
}

/** A fresh X25519 key pair {priv, pub} (priv clamped, as the SDK's keys are). */
export async function generateKeyPair(provider) {
  const priv = provider.randomBytes(32);
  priv[0] &= 248; priv[31] = (priv[31] & 127) | 64;
  return { priv, pub: await provider.x25519Base(priv) };
}

/** One direction of the transport: AES-256-GCM, nonce = 4 zero bytes || u64 BE counter. */
export class CipherState {
  constructor(provider, key = null) {
    if (key && key.length !== 32) throw new NoiseProtocolError("CipherState: AES-GCM key must be 32 bytes");
    this.p = provider; this.key = key; this.nonce = 0; this.poisoned = false;
    this.iv = new Uint8Array(12);
  }

  hasKey() { return this.key !== null; }

  _nextIv() {
    if (this.poisoned) throw new NoiseProtocolError("CipherState: poisoned after prior failure");
    if (this.nonce >= MAX_SAFE_NONCE) { this.poisoned = true; throw new NoiseProtocolError("CipherState: nonce exhausted"); }
    const n = this.nonce++;
    const hi = Math.floor(n / 4294967296), lo = n >>> 0, iv = this.iv;
    iv[4] = hi >>> 24; iv[5] = hi >>> 16; iv[6] = hi >>> 8; iv[7] = hi;
    iv[8] = lo >>> 24; iv[9] = lo >>> 16; iv[10] = lo >>> 8; iv[11] = lo;
    return iv;
  }

  encryptWithAd(ad, plaintext) {
    if (!this.key) return plaintext;
    const iv = this._nextIv();
    try { return this.p.aesgcmEncrypt(this.key, iv, ad, plaintext); } catch (e) { this.poisoned = true; throw e; }
  }

  decryptWithAd(ad, ciphertext) {
    if (!this.key) return ciphertext;
    const iv = this._nextIv();
    try { return this.p.aesgcmDecrypt(this.key, iv, ad, ciphertext); } catch (e) {
      this.poisoned = true;
      throw new NoiseProtocolError("CipherState: decrypt failed");
    }
  }
}

class SymmetricState {
  constructor(provider) {
    this.p = provider;
    const h = new Uint8Array(32);
    h.set(utf8Encode(PROTOCOL_NAME));
    this.h = h; this.ck = h; this.cipher = new CipherState(provider);
    this.mixHash(EMPTY); // empty prologue
  }
  mixHash(d) { this.h = this.p.sha256(concat(this.h, d)); }
  mixKey(ikm) {
    const [ck, k] = hkdf2(this.p, this.ck, ikm);
    this.ck = ck;
    this.cipher = new CipherState(this.p, k);
  }
  encryptAndHash(pt) { const c = this.cipher.encryptWithAd(this.h, pt); this.mixHash(c); return c; }
  decryptAndHash(c) { const pt = this.cipher.decryptWithAd(this.h, c); this.mixHash(c); return pt; }
  split() {
    const [k1, k2] = hkdf2(this.p, this.ck, EMPTY);
    this.ck = new Uint8Array(32);
    return [new CipherState(this.p, k1), new CipherState(this.p, k2)];
  }
}

/**
 * Noise XX initiator (noise_xx.py NoiseXXInitiator). The Muse client sends
 * empty payloads; payload arguments exist for the SDK vectors.
 * keys = { e: {priv, pub}, s: {priv, pub} } fixed keys for tests; omitted, fresh ones are made.
 */
export class NoiseXXInitiator {
  constructor(provider, keys = {}) {
    this.p = provider; this.fixed = keys || {};
    this.ss = new SymmetricState(provider);
    this.phase = "initialized";
    this.e = this.s = this.re = this.rs = null;
  }

  async writeMessage1(payload = EMPTY) {
    this._phase("initialized");
    try {
      this.e = this.fixed.e || await generateKeyPair(this.p);
      this.ss.mixHash(this.e.pub);
      const p = this.ss.encryptAndHash(payload);
      this.phase = "msg1";
      return concat(this.e.pub, p);
    } catch (e) { this.phase = "dead"; throw e; }
  }

  async readMessage2(msg) {
    this._phase("msg1");
    if (msg.length < MIN_MSG2_LEN) { this.phase = "dead"; throw new NoiseProtocolError(`NoiseXX: message 2 too short (${msg.length} < ${MIN_MSG2_LEN})`); }
    try {
      this.re = msg.slice(0, DH_LEN);
      this.ss.mixHash(this.re);
      this.ss.mixKey(await dh(this.p, this.e.priv, this.re));                         // ee
      this.rs = this.ss.decryptAndHash(msg.slice(DH_LEN, DH_LEN * 2 + TAG_LEN));       // s
      this.ss.mixKey(await dh(this.p, this.e.priv, this.rs));                         // es
      const payload = this.ss.decryptAndHash(msg.slice(DH_LEN * 2 + TAG_LEN));
      this.phase = "msg2";
      return payload;
    } catch (e) { this.phase = "dead"; throw e; }
  }

  /**
   * Make the static key pair before message 2 arrives (call it right after sending message 1).
   * The SDK makes s inside write_message3, which puts a whole X25519 key generation into the
   * responder's msg2 -> msg3 timeout window (ee, es, s keygen, se = 4 X25519 there). s is fresh
   * random either way and is drawn right after e, so the wire bytes and the RNG order are unchanged.
   */
  async prepareStatic() {
    if (this.phase === "dead") throw new NoiseProtocolError("NoiseXX: called on dead handshake");
    if (!this.s) this.s = this.fixed.s || await generateKeyPair(this.p);
    return this.s.pub;
  }

  async writeMessage3(payload = EMPTY) {
    this._phase("msg2");
    try {
      if (!this.s) this.s = this.fixed.s || await generateKeyPair(this.p);
      const encS = this.ss.encryptAndHash(this.s.pub);
      this.ss.mixKey(await dh(this.p, this.s.priv, this.re));                         // se
      const encP = this.ss.encryptAndHash(payload);
      this.phase = "msg3";
      return concat(encS, encP);
    } catch (e) { this.phase = "dead"; throw e; }
  }

  /** [send, recv] cipher states. Wipes the ephemeral private key. */
  split() {
    this._phase("msg3");
    this.phase = "split";
    const r = this.ss.split();
    if (this.e && !this.fixed.e) this.e.priv.fill(0);
    this.e = this.s = this.re = null;
    return r;
  }

  get handshakeHash() { return this.ss.h; }
  /** The responder's static key (the SDK does not pin it; an app may). */
  get remoteStatic() { return this.rs; }

  _phase(want) {
    if (this.phase === "dead") throw new NoiseProtocolError("NoiseXX: called on dead handshake");
    if (this.phase !== want) throw new NoiseProtocolError(`NoiseXX: wrong phase (expected ${want}, got ${this.phase})`);
  }
}

// ------------------------------------------------------------------------
// Responder (tests only: the in-process fake VM used by the loopback tests).
export class NoiseXXResponder {
  constructor(provider, keys = {}) { this.p = provider; this.fixed = keys; this.ss = new SymmetricState(provider); }
  async readMessage1WriteMessage2(m1, payload = EMPTY) {
    this.re = m1.slice(0, 32);
    this.ss.mixHash(this.re);
    this.ss.decryptAndHash(m1.slice(32));
    this.e = this.fixed.e || await generateKeyPair(this.p);
    this.s = this.fixed.s || await generateKeyPair(this.p);
    this.ss.mixHash(this.e.pub);
    this.ss.mixKey(await dh(this.p, this.e.priv, this.re));
    const encS = this.ss.encryptAndHash(this.s.pub);
    this.ss.mixKey(await dh(this.p, this.s.priv, this.re));
    return concat(this.e.pub, encS, this.ss.encryptAndHash(payload));
  }
  async readMessage3(m3) {
    this.rs = this.ss.decryptAndHash(m3.slice(0, 48));
    this.ss.mixKey(await dh(this.p, this.e.priv, this.rs));
    return this.ss.decryptAndHash(m3.slice(48));
  }
  split() { const [a, b] = this.ss.split(); return [b, a]; } // [send, recv] from the responder's side
}
