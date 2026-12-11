/*
 * aesgcm.c - compact AES-256-GCM (FIPS-197 + NIST SP 800-38D), freestanding C.
 *
 * - The AES S-box is generated at run time into the caller's stack frame (no 256-byte table
 *   in XIP flash, so no flash-cache timing channel). Lookups are byte-indexed in SRAM. The
 *   Cortex-M33 core has no data cache; that the ATS3085S puts no cache in front of SRAM is
 *   assumed, not verified. This is the usual "table AES on a cacheless MCU" trade-off; it is
 *   not bitsliced. Control flow is still data independent (verified on the M33 build).
 * - GHASH is a bitwise, branch-free GF(2^128) multiply (masks, no tables): constant time.
 * - Encryption only (GCM uses AES in counter mode); 96-bit nonce; 128-bit tag.
 * - No heap, no globals, no libc. ~0.6 KB of stack.
 *
 * Origin / license: written from scratch for this project from the FIPS-197 and SP 800-38D
 * specifications. Released under CC0-1.0 / public domain.
 */
#include "aesgcm.h"

#ifndef NC_FAST_AES
#define NC_FAST_AES 1
#endif
#if NC_FAST_AES
#define NC_AES_UNROLL _Pragma("clang loop unroll(full)")
#else
#define NC_AES_UNROLL
#endif

typedef struct {
    nc_u8 sbox[256];
    nc_u8 rk[240]; /* 15 round keys */
} aes_ctx;

static nc_u8 xtime(nc_u8 x) { return (nc_u8)((x << 1) ^ (0x1b & (0u - (x >> 7)))); }
static nc_u8 rotl8(nc_u8 x, int s) { return (nc_u8)((x << s) | (x >> (8 - s))); }

/* S-box from its definition: walk the multiplicative group with generator 3 (p) and its
 * inverse 3^-1 (q); sbox[p] = affine(q) where q = p^-1. Data independent of any secret. */
static void aes_gen_sbox(nc_u8 sb[256]) {
    nc_u8 p = 1, q = 1;
    do {
        p = (nc_u8)(p ^ xtime(p));      /* p *= 3 */
        q = (nc_u8)(q ^ (q << 1));      /* q /= 3 */
        q = (nc_u8)(q ^ (q << 2));
        q = (nc_u8)(q ^ (q << 4));
        if (q & 0x80) q ^= 0x09;
        sb[p] = (nc_u8)(q ^ rotl8(q, 1) ^ rotl8(q, 2) ^ rotl8(q, 3) ^ rotl8(q, 4) ^ 0x63);
    } while (p != 1);
    sb[0] = 0x63;
}

static void aes256_setup(aes_ctx *c, const nc_u8 key[32]) {
    aes_gen_sbox(c->sbox);
    nc_u8 *rk = c->rk;
    for (int i = 0; i < 32; i++) rk[i] = key[i];
    nc_u8 rcon = 1;
    for (int i = 32; i < 240; i += 4) {
        nc_u8 t0 = rk[i - 4], t1 = rk[i - 3], t2 = rk[i - 2], t3 = rk[i - 1];
        if ((i & 31) == 0) {
            nc_u8 u = t0;
            t0 = (nc_u8)(c->sbox[t1] ^ rcon);
            t1 = c->sbox[t2];
            t2 = c->sbox[t3];
            t3 = c->sbox[u];
            rcon = xtime(rcon);
        } else if ((i & 31) == 16) {
            t0 = c->sbox[t0]; t1 = c->sbox[t1]; t2 = c->sbox[t2]; t3 = c->sbox[t3];
        }
        rk[i] = rk[i - 32] ^ t0;
        rk[i + 1] = rk[i - 31] ^ t1;
        rk[i + 2] = rk[i - 30] ^ t2;
        rk[i + 3] = rk[i - 29] ^ t3;
    }
}

/* state is column-major: s[4*col + row] */
static void aes256_block(const aes_ctx *c, nc_u8 out[16], const nc_u8 in[16]) {
    nc_u8 s[16], t[16];
    for (int i = 0; i < 16; i++) s[i] = in[i] ^ c->rk[i];
    for (int r = 1; r <= 14; r++) {
        /* SubBytes + ShiftRows: row r of column c comes from column (c + row) mod 4 */
        NC_AES_UNROLL
        for (int i = 0; i < 16; i++) t[i] = c->sbox[s[((i + 4 * (i & 3)) & 15)]];
        if (r != 14) {
            NC_AES_UNROLL
            for (int col = 0; col < 16; col += 4) { /* MixColumns */
                nc_u8 a0 = t[col], a1 = t[col + 1], a2 = t[col + 2], a3 = t[col + 3];
                nc_u8 x = a0 ^ a1 ^ a2 ^ a3;
                t[col] = a0 ^ x ^ xtime(a0 ^ a1);
                t[col + 1] = a1 ^ x ^ xtime(a1 ^ a2);
                t[col + 2] = a2 ^ x ^ xtime(a2 ^ a3);
                t[col + 3] = a3 ^ x ^ xtime(a3 ^ a0);
            }
        }
        NC_AES_UNROLL
        for (int i = 0; i < 16; i++) s[i] = t[i] ^ c->rk[16 * r + i];
    }
    for (int i = 0; i < 16; i++) out[i] = s[i];
    nc_wipe(s, sizeof s);
    nc_wipe(t, sizeof t);
}

NC_API void nc_aes256_encrypt_block(nc_u8 out[16], const nc_u8 key[32], const nc_u8 in[16]) {
    aes_ctx c;
    aes256_setup(&c, key);
    aes256_block(&c, out, in);
    nc_wipe(&c, sizeof c);
}

/* ---- GCM ---- */
typedef struct {
    aes_ctx aes;
    nc_u32 h[4];   /* hash subkey H, big-endian words */
    nc_u32 x[4];   /* GHASH accumulator */
    nc_u8 j0[16];  /* pre-counter block */
    nc_u8 ctr[16];
    nc_u8 ks[16];
} gcm_ctx;

/* x = x * h in GF(2^128) with the GCM bit order; branch-free, no tables.
 * Bits of x are consumed MSB first; m is all-ones iff the current bit is set. */
static void ghash_mul(nc_u32 x[4], const nc_u32 h[4]) {
    nc_u32 z0 = 0, z1 = 0, z2 = 0, z3 = 0;
    nc_u32 v0 = h[0], v1 = h[1], v2 = h[2], v3 = h[3];
    for (int w = 0; w < 4; w++) {
        nc_u32 xw = x[w];
        for (int b = 0; b < 32; b++) {
            nc_u32 m = (nc_u32)((nc_i32)xw >> 31);
            xw <<= 1;
            z0 ^= v0 & m; z1 ^= v1 & m; z2 ^= v2 & m; z3 ^= v3 & m;
            nc_u32 r = 0xE1000000u & (nc_u32)((nc_i32)(v3 << 31) >> 31);
            v3 = (v3 >> 1) | (v2 << 31);
            v2 = (v2 >> 1) | (v1 << 31);
            v1 = (v1 >> 1) | (v0 << 31);
            v0 = (v0 >> 1) ^ r;
        }
    }
    x[0] = z0; x[1] = z1; x[2] = z2; x[3] = z3;
}

/* absorb n (<= 16) bytes, zero padded */
static void ghash_update(gcm_ctx *g, const nc_u8 *p, nc_u32 n) {
    for (nc_u32 i = 0; i < n; i++) g->x[i >> 2] ^= (nc_u32)p[i] << (24 - 8 * (i & 3));
    ghash_mul(g->x, g->h);
}

static void ghash_data(gcm_ctx *g, const nc_u8 *p, nc_u32 n) {
    while (n) {
        nc_u32 k = n < 16 ? n : 16;
        ghash_update(g, p, k);
        p += k;
        n -= k;
    }
}

static void gcm_init(gcm_ctx *g, const nc_u8 key[32], const nc_u8 nonce[12]) {
    aes256_setup(&g->aes, key);
    for (int i = 0; i < 16; i++) g->ks[i] = 0;
    aes256_block(&g->aes, g->ks, g->ks);
    for (int i = 0; i < 4; i++) {
        g->h[i] = ((nc_u32)g->ks[4 * i] << 24) | ((nc_u32)g->ks[4 * i + 1] << 16) |
                  ((nc_u32)g->ks[4 * i + 2] << 8) | g->ks[4 * i + 3];
        g->x[i] = 0;
    }
    for (int i = 0; i < 12; i++) g->j0[i] = nonce[i];
    g->j0[12] = 0; g->j0[13] = 0; g->j0[14] = 0; g->j0[15] = 1;
    for (int i = 0; i < 16; i++) g->ctr[i] = g->j0[i];
}

/* CTR keystream XOR (counter starts at inc32(J0)). out may equal in. */
static void gcm_ctr(gcm_ctx *g, nc_u8 *out, const nc_u8 *in, nc_u32 n) {
    while (n) {
        for (int i = 15; i >= 12; i--) if (++g->ctr[i]) break; /* inc32; public counter */
        aes256_block(&g->aes, g->ks, g->ctr);
        nc_u32 k = n < 16 ? n : 16;
        for (nc_u32 i = 0; i < k; i++) out[i] = in[i] ^ g->ks[i];
        out += k; in += k; n -= k;
    }
}

static void gcm_tag(gcm_ctx *g, nc_u8 tag[16], nc_u32 adlen, nc_u32 clen) {
    nc_u8 lb[16];
    nc_u32 w[4] = { adlen >> 29, adlen << 3, clen >> 29, clen << 3 };
    for (int i = 0; i < 16; i++) lb[i] = (nc_u8)(w[i >> 2] >> (24 - 8 * (i & 3)));
    ghash_update(g, lb, 16);
    aes256_block(&g->aes, g->ks, g->j0);
    for (int i = 0; i < 16; i++) tag[i] = (nc_u8)(g->ks[i] ^ (g->x[i >> 2] >> (24 - 8 * (i & 3))));
}

NC_API void nc_aes256gcm_seal(nc_u8 *out, const nc_u8 key[32], const nc_u8 nonce[12],
                              const nc_u8 *ad, nc_u32 adlen, const nc_u8 *pt, nc_u32 ptlen) {
    gcm_ctx g;
    gcm_init(&g, key, nonce);
    ghash_data(&g, ad, adlen);
    gcm_ctr(&g, out, pt, ptlen);
    ghash_data(&g, out, ptlen);
    gcm_tag(&g, out + ptlen, adlen, ptlen);
    nc_wipe(&g, sizeof g);
}

NC_API int nc_aes256gcm_open(nc_u8 *out, const nc_u8 key[32], const nc_u8 nonce[12],
                             const nc_u8 *ad, nc_u32 adlen, const nc_u8 *ct, nc_u32 ctlen) {
    if (ctlen < 16) return -1;
    nc_u32 n = ctlen - 16;
    gcm_ctx g;
    nc_u8 tag[16];
    gcm_init(&g, key, nonce);
    ghash_data(&g, ad, adlen);
    ghash_data(&g, ct, n);
    gcm_tag(&g, tag, adlen, n);
    nc_u32 d = 0;
    for (int i = 0; i < 16; i++) d |= tag[i] ^ ct[n + i];
    int ok = (int)((d - 1) >> 31); /* 1 iff d == 0 (d <= 255) */
    if (ok) gcm_ctr(&g, out, ct, n);
    else for (nc_u32 i = 0; i < n; i++) out[i] = 0;
    nc_wipe(&g, sizeof g);
    nc_wipe(tag, sizeof tag);
    return ok - 1;
}
