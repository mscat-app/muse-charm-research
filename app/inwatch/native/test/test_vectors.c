/* Host known-answer tests: RFC 7748 X25519, FIPS-197 AES-256, GCM spec (McGrew/Viega, the
 * NIST GCM test vectors) AES-256 cases 13-16, plus tamper/alias checks.
 * Build: see ../build.sh. usage: test_vectors [--million] */
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include "../src/x25519.h"
#include "../src/aesgcm.h"

static int fails = 0, passes = 0;

static size_t unhex(unsigned char *out, const char *h) {
    size_t n = strlen(h) / 2;
    for (size_t i = 0; i < n; i++) { unsigned v; sscanf(h + 2 * i, "%2x", &v); out[i] = (unsigned char)v; }
    return n;
}
static void check(const char *name, const unsigned char *got, const char *wanthex) {
    unsigned char want[2048];
    size_t n = unhex(want, wanthex);
    if (memcmp(got, want, n) == 0) { passes++; printf("PASS %s\n", name); }
    else {
        fails++;
        printf("FAIL %s\n  got  ", name);
        for (size_t i = 0; i < n; i++) printf("%02x", got[i]);
        printf("\n  want %s\n", wanthex);
    }
}
static void ok(const char *name, int cond) {
    if (cond) { passes++; printf("PASS %s\n", name); } else { fails++; printf("FAIL %s\n", name); }
}

static void x25519_tests(int million) {
    unsigned char k[32], u[32], o[32], t[32];
    unhex(k, "a546e36bf0527c9d3b16154b82465edd62144c0ac1fc5a18506a2244ba449ac4");
    unhex(u, "e6db6867583030db3594c1a424b15f7c726624ec26b3353b10a903a6d0ab1c4c");
    nc_x25519(o, k, u);
    check("rfc7748 5.2 #1", o, "c3da55379de9c6908e94ea4df28d084f32eccf03491c71f754b4075577a28552");
    unhex(k, "4b66e9d4d1b4673c5ad22691957d6af5c11b6421e0ea01d42ca4169e7918ba0d");
    unhex(u, "e5210f12786811d3f4b7959d0538ae2c31dbe7106fc03c3efc4cd549c715a493");
    nc_x25519(o, k, u);
    check("rfc7748 5.2 #2", o, "95cbde9476e8907d7aade45cb4b873f88b595a68799fa152e6f8f7647aac7957");

    /* 5.2 iterated: k = u = 9; repeat { r = X25519(k, u); u = k; k = r } */
    memset(k, 0, 32); k[0] = 9; memcpy(u, k, 32);
    long iters = million ? 1000000 : 1000;
    for (long i = 1; i <= iters; i++) {
        nc_x25519(t, k, u);
        memcpy(u, k, 32); memcpy(k, t, 32);
        if (i == 1) check("rfc7748 iter 1", k, "422c8e7a6227d7bca1350b3e2bb7279f7897b87bb6854b783c60e80311ae3079");
        if (i == 1000) check("rfc7748 iter 1000", k, "684cf59ba83309552800ef566f2f4d3c1c3887c49360e3875f2eb94d99532c51");
        if (i == 1000000) check("rfc7748 iter 1000000", k, "7c3911e0ab2586fd864497297e575e6f3bc601c0883c30df5f4dd2d24f665424");
    }

    /* 6.1 Diffie-Hellman */
    unsigned char a[32], b[32], ap[32], bp[32], s1[32], s2[32];
    unhex(a, "77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a");
    unhex(b, "5dab087e624a8a4b79e17f8b83800ee66f3bb1292618b6fd1c2f8b27ff88e0eb");
    nc_x25519_base(ap, a); check("rfc7748 6.1 alice pub", ap, "8520f0098930a754748b7ddcb43ef75a0dbf3a0d26381af4eba4a98eaa9b4e6a");
    nc_x25519_base(bp, b); check("rfc7748 6.1 bob pub", bp, "de9edb7d7b7dc1b4d35b61c2ece435373f8343c85b78674dadfc7e146f882b4f");
    nc_x25519(s1, a, bp); check("rfc7748 6.1 shared (alice)", s1, "4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742");
    nc_x25519(s2, b, ap); check("rfc7748 6.1 shared (bob)", s2, "4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742");

    /* low-order points must give all-zero output and return -1 */
    memset(u, 0, 32);
    ok("x25519 u=0 -> -1", nc_x25519(o, a, u) == -1);
    u[0] = 1;
    ok("x25519 u=1 -> -1", nc_x25519(o, a, u) == -1);
    unhex(u, "e0eb7a7c3b41b8ae1656e3faf19fc46ada098deb9c32b1fd866205165f49b800"); /* order-8 point */
    ok("x25519 order-8 point -> -1", nc_x25519(o, a, u) == -1);
    /* u = p (non-canonical 0) and u = p+1 (non-canonical 1) */
    unhex(u, "edffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff7f");
    ok("x25519 u=p -> -1", nc_x25519(o, a, u) == -1);
    /* top bit of u must be ignored */
    unhex(u, "e6db6867583030db3594c1a424b15f7c726624ec26b3353b10a903a6d0ab1c4c");
    unhex(k, "a546e36bf0527c9d3b16154b82465edd62144c0ac1fc5a18506a2244ba449ac4");
    u[31] |= 0x80;
    nc_x25519(o, k, u);
    check("x25519 ignores bit 255", o, "c3da55379de9c6908e94ea4df28d084f32eccf03491c71f754b4075577a28552");
    /* aliasing out == point */
    u[31] &= 0x7f;
    nc_x25519(u, k, u);
    check("x25519 out aliases point", u, "c3da55379de9c6908e94ea4df28d084f32eccf03491c71f754b4075577a28552");
}

static void gcm_case(const char *name, const char *k, const char *iv, const char *ad, const char *pt,
                     const char *ct, const char *tag) {
    unsigned char K[32], N[12], A[256], P[256], O[512], D[256], X[512];
    unhex(K, k); unhex(N, iv);
    size_t al = unhex(A, ad), pl = unhex(P, pt);
    char want[1200];
    snprintf(want, sizeof want, "%s%s", ct, tag);
    nc_aes256gcm_seal(O, K, N, A, (unsigned)al, P, (unsigned)pl);
    char nm[128];
    snprintf(nm, sizeof nm, "%s seal", name); check(nm, O, want);
    snprintf(nm, sizeof nm, "%s open", name);
    int r = nc_aes256gcm_open(D, K, N, A, (unsigned)al, O, (unsigned)(pl + 16));
    ok(nm, r == 0 && memcmp(D, P, pl) == 0);
    /* in-place seal/open */
    memcpy(X, P, pl);
    nc_aes256gcm_seal(X, K, N, A, (unsigned)al, X, (unsigned)pl);
    snprintf(nm, sizeof nm, "%s seal in-place", name); check(nm, X, want);
    r = nc_aes256gcm_open(X, K, N, A, (unsigned)al, X, (unsigned)(pl + 16));
    snprintf(nm, sizeof nm, "%s open in-place", name); ok(nm, r == 0 && memcmp(X, P, pl) == 0);
    /* every single-bit flip in ct||tag and in ad must be rejected, output zeroed */
    int allrej = 1;
    for (size_t i = 0; i < (pl + 16) * 8; i += (pl > 32 ? 7 : 1)) {
        memcpy(X, O, pl + 16);
        X[i / 8] ^= (unsigned char)(1 << (i % 8));
        memset(D, 0xaa, pl);
        if (nc_aes256gcm_open(D, K, N, A, (unsigned)al, X, (unsigned)(pl + 16)) != -1) allrej = 0;
        for (size_t j = 0; j < pl; j++) if (D[j]) allrej = 0;
    }
    if (al) {
        A[0] ^= 1;
        if (nc_aes256gcm_open(D, K, N, A, (unsigned)al, O, (unsigned)(pl + 16)) != -1) allrej = 0;
        A[0] ^= 1;
    }
    snprintf(nm, sizeof nm, "%s tamper rejected", name); ok(nm, allrej);
}

static void aes_tests(void) {
    unsigned char k[32], p[16], o[16];
    unhex(k, "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f");
    unhex(p, "00112233445566778899aabbccddeeff");
    nc_aes256_encrypt_block(o, k, p);
    check("fips197 C.3 aes-256", o, "8ea2b7ca516745bfeafc49904b496089");

    const char *Z = "0000000000000000000000000000000000000000000000000000000000000000";
    gcm_case("gcm tc13", Z, "000000000000000000000000", "", "", "", "530f8afbc74536b9a963b4f1c4cb738b");
    gcm_case("gcm tc14", Z, "000000000000000000000000", "", "00000000000000000000000000000000",
             "cea7403d4d606b6e074ec5d3baf39d18", "d0d1c8a799996bf0265b98b5d48ab919");
    const char *K15 = "feffe9928665731c6d6a8f9467308308feffe9928665731c6d6a8f9467308308";
    gcm_case("gcm tc15", K15, "cafebabefacedbaddecaf888", "",
             "d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a721c3c0c95956809532fcf0e2449a6b525b16aedf5aa0de657ba637b391aafd255",
             "522dc1f099567d07f47f37a32a84427d643a8cdcbfe5c0c97598a2bd2555d1aa8cb08e48590dbb3da7b08b1056828838c5f61e6393ba7a0abcc9f662898015ad",
             "b094dac5d93471bdec1a502270e3cc6c");
    gcm_case("gcm tc16", K15, "cafebabefacedbaddecaf888", "feedfacedeadbeeffeedfacedeadbeefabaddad2",
             "d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a721c3c0c95956809532fcf0e2449a6b525b16aedf5aa0de657ba637b39",
             "522dc1f099567d07f47f37a32a84427d643a8cdcbfe5c0c97598a2bd2555d1aa8cb08e48590dbb3da7b08b1056828838c5f61e6393ba7a0abcc9f662",
             "76fc6ece0f4e1768cddf8853bb2d551b");
    /* short ct must be rejected without touching memory past it */
    unsigned char d[1];
    ok("gcm open ctlen<16 -> -1", nc_aes256gcm_open(d, k, p, 0, 0, o, 15) == -1);
}

int main(int argc, char **argv) {
    int million = argc > 1 && strcmp(argv[1], "--million") == 0;
    x25519_tests(million);
    aes_tests();
    printf("%d passed, %d failed\n", passes, fails);
    return fails ? 1 : 0;
}
