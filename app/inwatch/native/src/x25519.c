/*
 * x25519.c - compact, constant-time RFC 7748 X25519 for Cortex-M33 (and any 32-bit target).
 *
 * Field elements use the SUPERCOP "ref10" representation: 10 signed 32-bit limbs in radix
 * 2^25.5 (limb i holds bits [ceil(25.5*i), ceil(25.5*(i+1))) : 26,25,26,25,... bits).
 * Products are accumulated in int64 (SMULL/SMLAL; fixed-latency on Cortex-M4/M33 -- unlike the
 * early-terminating multiplier of Cortex-M3). fe_mul is a column-wise schoolbook product whose
 * loops over public indices are fully unrolled by the compiler (NC_FAST_MUL=0 keeps them as
 * loops: ~1.4 KB smaller, ~4x slower).
 * Inversion is z^(p-2) with the ref10 addition chain (public, fixed sequence).
 * The Montgomery ladder is RFC 7748 section 5 with a masked conditional swap.
 *
 * Constant time: no secret-dependent branches or memory indices. All loop bounds and
 * array indices depend only on public loop counters.
 *
 * Origin / license: written from scratch for this project, following the public-domain
 * designs of SUPERCOP ref10 (Bernstein, Duif, Lange, Schwabe, Yang) and TweetNaCl
 * (Bernstein, van Gastel, Janssen, Lange, Schwabe, Smetsers). No code was copied.
 * This file is released under CC0-1.0 / public domain.
 *
 * Bounds (ref10 style): a "carried" element has |limb| <= 2^25 (even) / 2^24 (odd), or the
 * non-negative frombytes output (< 2^26 / 2^25). fe_mul accepts operands that are the sum or
 * difference of two carried elements: |f_i| <= 2^26 (even) / 2^25 (odd), so 2*f_odd <= 2^26,
 * 19*g_i < 19*2^26+19 < 2^31, every product < 2^57.3 and each of the 10 accumulated terms
 * per output limb keeps |t_k| < 2^61. fe_carry brings every limb back to the carried range
 * (limb 1 may end up to 2^24 + 2^15, which the bounds above absorb with ample margin).
 * Verified: RFC 7748 vectors incl. the 1,000,000-iteration test, 3000+ random and edge-case
 * differential tests against OpenSSL (node:crypto), identical PC and memory-address traces for
 * different secrets on the Cortex-M33 build (see ../README.md).
 */
#include "x25519.h"

typedef nc_i32 fe[10];

static void fe_copy(fe h, const fe f) { for (int i = 0; i < 10; i++) h[i] = f[i]; }
static void fe_set(fe h, nc_i32 v) { h[0] = v; for (int i = 1; i < 10; i++) h[i] = 0; }
static void fe_add(fe h, const fe f, const fe g) { for (int i = 0; i < 10; i++) h[i] = f[i] + g[i]; }
static void fe_sub(fe h, const fe f, const fe g) { for (int i = 0; i < 10; i++) h[i] = f[i] - g[i]; }

static void fe_cswap(fe f, fe g, nc_u32 b) {
    nc_i32 m = -(nc_i32)b; /* b in {0,1} */
    for (int i = 0; i < 10; i++) {
        nc_i32 x = m & (f[i] ^ g[i]);
        f[i] ^= x;
        g[i] ^= x;
    }
}

#ifndef NC_FAST_MUL
#define NC_FAST_MUL 1
#endif
#if NC_FAST_MUL
#define NC_UNROLL _Pragma("clang loop unroll(full)")
#else
#define NC_UNROLL
#endif
/* Reduce 10 int64 accumulators to a carried field element (rounding carries, 2^255 = 19).
 * The remainder of each limb fits in 32 bits, so it is computed mod 2^32; only the carries are
 * 64-bit. The carry out of limb 9 (< 2^37) is folded into limb 0 in 64 bits, then limb 0 is
 * carried once more into limb 1 (that carry is < 2^15). */
static void fe_carry(fe h, nc_i64 t[10]) {
    NC_UNROLL
    for (int i = 0; i < 9; i++) {
        int s = 26 - (i & 1);
        nc_i64 c = (t[i] + ((nc_i64)1 << (s - 1))) >> s;
        h[i] = (nc_i32)((nc_u32)t[i] - ((nc_u32)c << s));
        t[i + 1] += c;
    }
    nc_i64 c9 = (t[9] + ((nc_i64)1 << 24)) >> 25;
    h[9] = (nc_i32)((nc_u32)t[9] - ((nc_u32)c9 << 25));
    nc_i64 x = (nc_i64)h[0] + 19 * c9;
    nc_i64 c0 = (x + ((nc_i64)1 << 25)) >> 26;
    h[0] = (nc_i32)((nc_u32)x - ((nc_u32)c0 << 26));
    h[1] += (nc_i32)c0;
}

/* h = f * g mod p. h may alias f and/or g.
 * Column-wise schoolbook product; both loops are fully unrolled (NC_FAST_MUL, default on) so
 * every index test below folds at compile time and each output limb is one SMLAL chain. */
static void fe_mul(fe h, const fe f, const fe g) {
    nc_i64 t[10];
    nc_i32 g19[10], f2[10];
    NC_UNROLL
    for (int i = 0; i < 10; i++) { g19[i] = 19 * g[i]; f2[i] = 2 * f[i]; }
    NC_UNROLL
    for (int k = 0; k < 10; k++) {
        nc_i64 acc = 0;
        NC_UNROLL
        for (int i = 0; i < 10; i++) {
            int j = k - i;
            int wrap = j < 0;
            if (wrap) j += 10;                          /* 2^255 == 19 (mod p) */
            nc_i32 a = (i & j & 1) ? f2[i] : f[i];      /* both odd: weight(i)*weight(j) = 2*weight(k) */
            nc_i32 b = wrap ? g19[j] : g[j];
            acc += (nc_i64)a * b;
        }
        t[k] = acc;
    }
    fe_carry(h, t);
}

static void fe_sq(fe h, const fe f) { fe_mul(h, f, f); }

/* h = f * k for a small public constant k (< 2^17). */
static void fe_mul_small(fe h, const fe f, nc_i32 k) {
    nc_i64 t[10];
    for (int i = 0; i < 10; i++) t[i] = (nc_i64)f[i] * k;
    fe_carry(h, t);
}

static void fe_sqn(fe h, const fe f, int n) {
    fe_sq(h, f);
    while (--n > 0) fe_sq(h, h);
}

/* h = z^(p-2) = 1/z with the ref10 addition chain (254 squarings, 11 multiplications). */
static void fe_invert(fe h, const fe z) {
    fe t0, t1, t2, t3;
    fe_sq(t0, z);              /* z^2 */
    fe_sqn(t1, t0, 2);         /* z^8 */
    fe_mul(t1, z, t1);         /* z^9 */
    fe_mul(t0, t0, t1);        /* z^11 */
    fe_sq(t2, t0);             /* z^22 */
    fe_mul(t1, t1, t2);        /* z^(2^5-1) */
    fe_sqn(t2, t1, 5);
    fe_mul(t1, t2, t1);        /* z^(2^10-1) */
    fe_sqn(t2, t1, 10);
    fe_mul(t2, t2, t1);        /* z^(2^20-1) */
    fe_sqn(t3, t2, 20);
    fe_mul(t2, t3, t2);        /* z^(2^40-1) */
    fe_sqn(t2, t2, 10);
    fe_mul(t1, t2, t1);        /* z^(2^50-1) */
    fe_sqn(t2, t1, 50);
    fe_mul(t2, t2, t1);        /* z^(2^100-1) */
    fe_sqn(t3, t2, 100);
    fe_mul(t2, t3, t2);        /* z^(2^200-1) */
    fe_sqn(t2, t2, 50);
    fe_mul(t1, t2, t1);        /* z^(2^250-1) */
    fe_sqn(t1, t1, 5);         /* z^(2^255-2^5) */
    fe_mul(h, t1, t0);         /* z^(2^255-21) = z^(p-2) */
}

static nc_u32 ld32le(const nc_u8 *p) {
    return (nc_u32)p[0] | ((nc_u32)p[1] << 8) | ((nc_u32)p[2] << 16) | ((nc_u32)p[3] << 24);
}

/* Little-endian 255-bit decode (bit 255 ignored). Limbs are non-negative, < 2^26 / 2^25. */
static void fe_frombytes(fe h, const nc_u8 s[32]) {
    int off = 0;
    for (int i = 0; i < 10; i++) {
        int w = 26 - (i & 1);
        h[i] = (nc_i32)((ld32le(s + (off >> 3)) >> (off & 7)) & ((1u << w) - 1));
        off += w; /* max: off=230 -> bytes 28..31, (off&7)+w <= 32 for every limb */
    }
}

/* Canonical encoding (fully reduced mod p). Input must be carried. */
static void fe_tobytes(nc_u8 s[32], const fe f) {
    fe h;
    fe_copy(h, f);
    nc_i32 q = (19 * h[9] + ((nc_i32)1 << 24)) >> 25;
    for (int i = 0; i < 10; i++) q = (h[i] + q) >> (26 - (i & 1));
    /* q = floor(h / p) in {0,1}: h - q*p = h + 19q - q*2^255 */
    h[0] += 19 * q;
    for (int i = 0; i < 10; i++) {
        int w = 26 - (i & 1);
        nc_i32 c = h[i] >> w;
        h[i] -= c * ((nc_i32)1 << w);
        if (i < 9) h[i + 1] += c; /* carry out of limb 9 is the q*2^255 term: dropped */
    }
    nc_u64 acc = 0;
    int bits = 0, o = 0;
    for (int i = 0; i < 10; i++) {
        acc |= (nc_u64)(nc_u32)h[i] << bits;
        bits += 26 - (i & 1);
        while (bits >= 8) { s[o++] = (nc_u8)acc; acc >>= 8; bits -= 8; }
    }
    s[31] = (nc_u8)acc; /* 255 = 31*8 + 7 */
    nc_wipe(h, sizeof h);
}

NC_API int nc_x25519(nc_u8 out[32], const nc_u8 scalar[32], const nc_u8 point[32]) {
    nc_u8 e[32];
    fe x1, x2, z2, x3, z3, a, b, c, d, aa, bb;
    for (int i = 0; i < 32; i++) e[i] = scalar[i];
    e[0] &= 248;
    e[31] &= 127;
    e[31] |= 64;
    fe_frombytes(x1, point);
    fe_set(x2, 1);
    fe_set(z2, 0);
    fe_copy(x3, x1);
    fe_set(z3, 1);
    nc_u32 swap = 0;
    for (int pos = 254; pos >= 0; pos--) {
        nc_u32 bit = (e[pos >> 3] >> (pos & 7)) & 1;
        swap ^= bit;
        fe_cswap(x2, x3, swap);
        fe_cswap(z2, z3, swap);
        swap = bit;
        fe_add(a, x2, z2);   /* A  = x2 + z2 */
        fe_sub(b, x2, z2);   /* B  = x2 - z2 */
        fe_add(c, x3, z3);   /* C  = x3 + z3 */
        fe_sub(d, x3, z3);   /* D  = x3 - z3 */
        fe_mul(d, d, a);     /* DA */
        fe_mul(c, c, b);     /* CB */
        fe_sq(aa, a);        /* AA */
        fe_sq(bb, b);        /* BB */
        fe_add(x3, d, c);
        fe_sq(x3, x3);       /* x3 = (DA + CB)^2 */
        fe_sub(z3, d, c);
        fe_sq(z3, z3);
        fe_mul(z3, z3, x1);  /* z3 = x1 * (DA - CB)^2 */
        fe_mul(x2, aa, bb);  /* x2 = AA * BB */
        fe_sub(b, aa, bb);   /* E  = AA - BB */
        fe_mul_small(a, b, 121665);
        fe_add(a, a, aa);
        fe_mul(z2, b, a);    /* z2 = E * (AA + a24 * E) */
    }
    fe_cswap(x2, x3, swap);
    fe_cswap(z2, z3, swap);
    fe_invert(z2, z2);
    fe_mul(x2, x2, z2);
    fe_tobytes(out, x2);

    nc_u32 nz = 0;
    for (int i = 0; i < 32; i++) nz |= out[i];
    nc_wipe(e, sizeof e);
    nc_wipe(x2, sizeof x2); nc_wipe(z2, sizeof z2); nc_wipe(x3, sizeof x3); nc_wipe(z3, sizeof z3);
    nc_wipe(a, sizeof a); nc_wipe(b, sizeof b); nc_wipe(c, sizeof c); nc_wipe(d, sizeof d);
    nc_wipe(aa, sizeof aa); nc_wipe(bb, sizeof bb);
    /* -1 iff all zero, without a data-dependent branch on the bytes themselves */
    return (int)((((nz | (0u - nz)) >> 31) & 1) - 1);
}

NC_API int nc_x25519_base(nc_u8 out[32], const nc_u8 scalar[32]) {
    nc_u8 nine[32];
    for (int i = 0; i < 32; i++) nine[i] = 0;
    nine[0] = 9;
    return nc_x25519(out, scalar, nine);
}
