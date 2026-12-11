"""Replay the Muse SDK Noise_XX_25519_AESGCM_SHA256 handshake vectors with the NATIVE C X25519
and AES-256-GCM (host build, loaded via ctypes). SHA-256/HMAC/HKDF come from hashlib/hmac.

Checks, for every case in esp32/tests/vectors/device_handshake_transcript_v1.json:
  * X25519(priv, 9) == pub for all four key pairs
  * the three DH outputs (ee, es, se) agree between both sides AND equal the SDK reference
    implementation's own _x25519_dh (musegadget.noise.noise_xx, pyca/cryptography)
  * msg1_wire, h1, msg2_wire (responder writes with native AES-GCM), h2, msg2 payload
    (initiator decrypts with native AES-GCM), msg3_wire, final handshake hash, and both
    transport_check ciphertexts -- byte for byte.

usage: venv-gadget/bin/python noise_replay.py <libnc.dylib> <vectors.json>
       (PYTHONPATH must contain muse-gadget-sdk/linux/src for the SDK cross-check)
"""
import ctypes, hashlib, hmac, json, sys, ast

lib = ctypes.CDLL(sys.argv[1])
vec = json.load(open(sys.argv[2]))
lib.nc_x25519.restype = ctypes.c_int
lib.nc_aes256gcm_open.restype = ctypes.c_int

try:
    from musegadget.noise import noise_xx as sdk
    from cryptography.hazmat.primitives.asymmetric import x25519 as pyx
except Exception as e:  # pragma: no cover
    sdk = None
    print('WARN: SDK reference not importable, DH cross-check skipped:', e)

def X(k, u):
    out = ctypes.create_string_buffer(32)
    r = lib.nc_x25519(out, bytes(k), bytes(u))
    if r != 0:
        raise ValueError('low-order point')
    return out.raw

def seal(k, n, ad, pt):
    out = ctypes.create_string_buffer(len(pt) + 16)
    lib.nc_aes256gcm_seal(out, bytes(k), (b'\0' * 4) + n.to_bytes(8, 'big'), bytes(ad), len(ad), bytes(pt), len(pt))
    return out.raw

def open_(k, n, ad, ct):
    out = ctypes.create_string_buffer(max(len(ct) - 16, 1))
    r = lib.nc_aes256gcm_open(out, bytes(k), (b'\0' * 4) + n.to_bytes(8, 'big'), bytes(ad), len(ad), bytes(ct), len(ct))
    if r != 0:
        raise ValueError('bad tag')
    return out.raw[:len(ct) - 16]

def hkdf(ck, ikm, n=2):
    t = hmac.new(ck, ikm, hashlib.sha256).digest()
    o1 = hmac.new(t, b'\x01', hashlib.sha256).digest()
    o2 = hmac.new(t, o1 + b'\x02', hashlib.sha256).digest()
    return o1, o2

class SS:
    def __init__(self):
        name = b'Noise_XX_25519_AESGCM_SHA256'
        self.h = name + b'\0' * (32 - len(name))
        self.ck = self.h
        self.k = None; self.n = 0
        self.mix_hash(b'')  # empty prologue
    def mix_hash(self, d): self.h = hashlib.sha256(self.h + d).digest()
    def mix_key(self, ikm):
        self.ck, self.k = hkdf(self.ck, ikm); self.n = 0
    def enc(self, pt):
        if self.k is None: c = pt
        else: c = seal(self.k, self.n, self.h, pt); self.n += 1
        self.mix_hash(c); return c
    def dec(self, c):
        if self.k is None: p = c
        else: p = open_(self.k, self.n, self.h, c); self.n += 1
        self.mix_hash(c); return p
    def split(self): return hkdf(self.ck, b'')

fails = 0
def eq(name, got, want_hex):
    global fails
    ok = got.hex() == want_hex
    if not ok: fails += 1
    print(('PASS ' if ok else 'FAIL ') + name + ('' if ok else f'\n  got  {got.hex()[:160]}\n  want {want_hex[:160]}'))

H = bytes.fromhex
for c in vec['cases']:
    n = c['name']
    isk, iek = H(c['initiator_static_private_hex']), H(c['initiator_ephemeral_private_hex'])
    rsk, rek = H(c['responder_static_private_hex']), H(c['responder_ephemeral_private_hex'])
    nine = b'\x09' + b'\0' * 31
    pubs = {}
    for who, k in (('initiator_static', isk), ('initiator_ephemeral', iek), ('responder_static', rsk), ('responder_ephemeral', rek)):
        pubs[who] = X(k, nine)
        eq(f'{n}: X25519({who}_private, 9) == {who}_public', pubs[who], c[f'{who}_public_hex'])
    # DH outputs: both sides, plus the SDK's own implementation
    dh = {
        'ee': (X(iek, pubs['responder_ephemeral']), X(rek, pubs['initiator_ephemeral']), iek, pubs['responder_ephemeral']),
        'es': (X(iek, pubs['responder_static']), X(rsk, pubs['initiator_ephemeral']), iek, pubs['responder_static']),
        'se': (X(isk, pubs['responder_ephemeral']), X(rek, pubs['initiator_static']), isk, pubs['responder_ephemeral']),
    }
    for t, (a, b, k, u) in dh.items():
        if sdk is not None:
            ref = sdk._x25519_dh(pyx.X25519PrivateKey.from_private_bytes(k), u)
            eq(f'{n}: DH {t} native(initiator) == native(responder) == SDK _x25519_dh  [{a.hex()[:16]}..]', a if a == b else b'', ref.hex())
        else:
            eq(f'{n}: DH {t} initiator == responder', a, b.hex())

    I, R = SS(), SS()
    # msg1: -> e (+ cleartext payload)
    p1 = H(c['msg1_payload_hex'])
    I.mix_hash(pubs['initiator_ephemeral']); m1 = pubs['initiator_ephemeral'] + I.enc(p1)
    eq(f'{n}: msg1_wire', m1, c['msg1_wire_hex'])
    eq(f'{n}: h1', I.h, c['h1_hex'])
    re = m1[:32]; R.mix_hash(re); R.dec(m1[32:])
    # msg2: <- e, ee, s, es (+ payload) written by the responder with native AES-GCM
    p2 = H(c['msg2_payload_hex'])
    R.mix_hash(pubs['responder_ephemeral']); m2 = pubs['responder_ephemeral']
    R.mix_key(X(rek, re))
    m2 += R.enc(pubs['responder_static'])
    R.mix_key(X(rsk, re))
    m2 += R.enc(p2)
    eq(f'{n}: msg2_wire ({len(m2)} B, native seal)', m2, c['msg2_wire_hex'])
    # initiator reads msg2 with native AES-GCM open
    m2w = H(c['msg2_wire_hex'])
    I.mix_hash(m2w[:32]); I.mix_key(X(iek, m2w[:32]))
    rs = I.dec(m2w[32:80]); I.mix_key(X(iek, rs))
    p2r = I.dec(m2w[80:])
    eq(f'{n}: msg2 payload decrypted (native open)', p2r, c['msg2_payload_hex'])
    eq(f'{n}: responder static from msg2', rs, c['responder_static_public_hex'])
    eq(f'{n}: h2', I.h, c['h2_hex'])
    # msg3: -> s, se (+ payload)
    p3 = H(c['msg3_payload_hex'])
    m3 = I.enc(pubs['initiator_static']); I.mix_key(X(isk, m2w[:32])); m3 += I.enc(p3)  # se
    eq(f'{n}: msg3_wire', m3, c['msg3_wire_hex'])
    eq(f'{n}: final handshake hash', I.h, c['final_handshake_hash_hex'])
    # responder reads msg3
    R.dec(m3[:48]) ; R.mix_key(X(rek, pubs['initiator_static'])); R.dec(m3[48:])
    eq(f'{n}: responder final hash', R.h, c['final_handshake_hash_hex'])
    # transport check: nonce 0, empty AD, initiator sends with k1
    tc = c['transport_check']
    if isinstance(tc, str):
        tc = ast.literal_eval(tc)
    k1, k2 = I.split()
    eq(f'{n}: transport i->r', seal(k1, 0, b'', H(tc['initiator_to_responder_plaintext_hex'])), tc['initiator_to_responder_hex'])
    eq(f'{n}: transport r->i', seal(k2, 0, b'', H(tc['responder_to_initiator_plaintext_hex'])), tc['responder_to_initiator_hex'])
    eq(f'{n}: transport r->i open', open_(k2, 0, b'', H(tc['responder_to_initiator_hex'])), tc['responder_to_initiator_plaintext_hex'])

print('noise_replay:', 'ALL PASS' if not fails else f'{fails} FAILED')
sys.exit(1 if fails else 0)
