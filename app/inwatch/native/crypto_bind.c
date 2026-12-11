/*
 * crypto_bind.c - Glyphix JS bindings for native X25519, AES-256-GCM and the hardware TRNG of
 * DT Ultra 4 Pro fw 1.77.1 (C191 D2, Actions ATS3085S, app.bin sha1
 * fe1582d317ffc8c7f7d768ab2d76fc0ddbb7c27d). Freestanding Thumb-2, no libc, no heap except the
 * JS ArrayBuffers returned to the caller, no writable globals (minilink has no .data/.bss).
 *
 * Single translation unit: this file #includes the crypto core, so it can be compiled alone,
 * or #included at the end of gxws.c (every identifier here is nc_/NCFW_/gxws_ prefixed and
 * does not collide with gxws.c).
 *
 * JS API (methods added to the system.test object by gxws_crypto_register(obj)):
 *   x25519(scalar:ArrayBuffer(32), point:ArrayBuffer(32))  -> ArrayBuffer(32) | null
 *        null on bad arguments or an all-zero result (low-order point).
 *   aesgcmSeal(key:AB(32), nonce:AB(12), ad:AB|null|undefined, pt:AB) -> ArrayBuffer(pt+16) | null
 *   aesgcmOpen(key:AB(32), nonce:AB(12), ad:AB|null|undefined, ct:AB(>=16))
 *        -> ArrayBuffer(ct-16) on success, the number 0 on success with an EMPTY plaintext
 *           (avoids a zero-length native ArrayBuffer allocation), null on auth failure / bad args.
 *   random(n:int 1..4096) -> ArrayBuffer(n) of raw TRNG output | null (TRNG self-test failed or
 *        the ready bit did not come within NC_TRNG_READY_SPINS polls)
 *   cryptoVersion -> "gxcrypto-0.1"
 * Arguments must be real ArrayBuffers (pass u8.buffer only if u8 covers the whole buffer).
 * A non-ArrayBuffer object makes the firmware's JS_GetArrayBuffer leave a pending TypeError
 * in the QuickJS context; the call still returns null.
 *
 * JsCall ABI (same as gxws.c, proven in bindings/PATCH_PLAN.md section 2):
 *   void fn(JsValue *sret, const JsCallContext *ctx); ctx = {vm @0, this @8, args @0x10, argc @0x14}
 *   JsValue = NaN-boxed {u32 lo; s32 tag}; tag 0 int, 2 null, 3 undefined.
 *
 * License: CC0-1.0 / public domain (written for this project).
 */
#define NC_API static __attribute__((unused))
#include "src/nc_types.h"
#include "src/x25519.c"
#include "src/aesgcm.c"

#ifndef NC_EXPORT
#define NC_EXPORT __attribute__((used))
#endif

typedef struct { nc_u32 lo; nc_i32 tag; } nc_jsv_t;
typedef struct {
    void *vm;
    nc_u32 pad;
    nc_jsv_t self;
    const nc_jsv_t *args;
    nc_i32 argc;
} nc_jsctx_t;
typedef struct { nc_u32 ref, len, cap; char data[1]; } nc_gxstrdata_t;
typedef struct { nc_gxstrdata_t *d; } nc_gxstr_t;
typedef void (*nc_jsfn_t)(nc_jsv_t *, const nc_jsctx_t *);

#define NC_TAG_INT 0
#define NC_TAG_NULL 2
#define NC_TAG_UNDEFINED 3

#ifndef NC_FW_MOCK
#define NCFW(addr, type) ((type)(addr))
/* Glyphix JS API (same addresses as gxws.c; sigmatched, bindings/sigs.tsv + verify_addrs.txt) */
#define ncfw_newObject       NCFW(0x102414ab, void (*)(nc_jsv_t *ret, void *vm))
#define ncfw_setPropertyCstr NCFW(0x101c379d, int (*)(const nc_jsv_t *obj, const char *name, nc_jsv_t *val))
#define ncfw_JsValueFromFn   NCFW(0x101c31e9, void (*)(nc_jsv_t *self, nc_jsfn_t fn))
#define ncfw_JsValueFromStr  NCFW(0x101c3181, void (*)(nc_jsv_t *self, const nc_gxstr_t *s))
#define ncfw_JsValueDtor     NCFW(0x101c3285, void (*)(nc_jsv_t *self))
#define ncfw_toInt           NCFW(0x101c3501, nc_i32 (*)(const nc_jsv_t *self))
#define ncfw_isObject        NCFW(0x1024140d, int (*)(const nc_jsv_t *self))
#define ncfw_arrayBuffer     NCFW(0x101c396d, nc_u8 *(*)(const nc_jsv_t *self))
#define ncfw_arrayBufferLen  NCFW(0x101c3989, nc_u32 (*)(const nc_jsv_t *self))
#define ncfw_newArrayBuffer  NCFW(0x101c3c89, void (*)(nc_jsv_t *ret, void *vm, nc_u32 n))
#define ncfw_StringCstr      NCFW(0x101e2ffd, void (*)(nc_gxstr_t *self, const char *s))
#define ncfw_StringDtor      NCFW(0x101e301d, void (*)(nc_gxstr_t *self))
/* Actions SE TRNG HAL (identified in app.bin; see README.md "TRNG"):
 *   0x1009bf80 se_trng_init(void)                       -> 0   (clock on, reset, TRNG enable)
 *   0x1009bff4 hal_trng_get_generated_random_number(u32 *lo, u32 *hi) -> 0  (one 64-bit sample)
 *   0x1009bfa8 se_trng_deinit(void)                     -> 0 | -EAGAIN (clock off unless SE busy)
 * The HAL's get busy-waits on the ready bit WITHOUT a bound, and we sample under BASEPRI. So the
 * sample is taken by ncfw_trng_sample below: the same register sequence as 0x1009bff4 (disassembled
 * in README.md "TRNG"), with a bounded wait. init/deinit stay the vendor's functions. */
#define ncfw_se_trng_init    NCFW(0x1009bf81, int (*)(void))
#define ncfw_se_trng_deinit  NCFW(0x1009bfa9, int (*)(void))
#define NC_TRNG_CTRL  0x40020400u   /* bit 0 start, bit 31 ready (read-only), 0x780/0xc6 config bits */
#define NC_TRNG_LO    0x40020404u
#define NC_TRNG_HI    0x40020408u
#ifndef NC_TRNG_READY_SPINS
#define NC_TRNG_READY_SPINS 200000u /* >= 2M cycles (~20 ms at 96 MHz); the HAL waits forever */
#endif
/* One 64-bit sample: 0, or -1 if the ready bit did not come within NC_TRNG_READY_SPINS polls.
 * 0x1009bff4 does: v = (ctrl & ~0xc6) | 0x780; ctrl = v; ctrl = v | 1; while (!(ctrl & 1<<31));
 *                  lo = [0x404]; hi = [0x408]; ctrl &= ~1; return 0. */
static int ncfw_trng_sample(nc_u32 *lo, nc_u32 *hi) {
    volatile nc_u32 *ctl = (volatile nc_u32 *)NC_TRNG_CTRL;
    nc_u32 v = (*ctl & ~0xc6u) | 0x780u;
    *ctl = v;
    *ctl = v | 1u;
    for (nc_u32 n = NC_TRNG_READY_SPINS; (nc_i32)*ctl >= 0;) {
        if (--n == 0) { *ctl &= ~1u; return -1; }
    }
    *lo = *(volatile nc_u32 *)NC_TRNG_LO;
    *hi = *(volatile nc_u32 *)NC_TRNG_HI;
    *ctl &= ~1u;
    return 0;
}
#else
/* host unit test: the test file provides these */
void ncfw_newObject(nc_jsv_t *ret, void *vm);
int ncfw_setPropertyCstr(const nc_jsv_t *obj, const char *name, nc_jsv_t *val);
void ncfw_JsValueFromFn(nc_jsv_t *self, nc_jsfn_t fn);
void ncfw_JsValueFromStr(nc_jsv_t *self, const nc_gxstr_t *s);
void ncfw_JsValueDtor(nc_jsv_t *self);
nc_i32 ncfw_toInt(const nc_jsv_t *self);
int ncfw_isObject(const nc_jsv_t *self);
nc_u8 *ncfw_arrayBuffer(const nc_jsv_t *self);
nc_u32 ncfw_arrayBufferLen(const nc_jsv_t *self);
void ncfw_newArrayBuffer(nc_jsv_t *ret, void *vm, nc_u32 n);
void ncfw_StringCstr(nc_gxstr_t *self, const char *s);
void ncfw_StringDtor(nc_gxstr_t *self);
int ncfw_se_trng_init(void);
int ncfw_trng_sample(nc_u32 *lo, nc_u32 *hi); /* 0, or -1 = ready bit timed out */
int ncfw_se_trng_deinit(void);
#endif

#define NC_MAX_BUF (1u << 20)   /* 1 MiB: far above any Muse frame, keeps n+16 from overflowing */
#define NC_MAX_RANDOM 4096

/* Same lock Zephyr's irq_lock() uses on this build (ARMv8-M Mainline: BASEPRI_MAX = 0x20, as the
 * firmware's own clock/reset helpers 0x1009b1a4/0x1009b118 do): blocks thread preemption and
 * ordinary IRQs, keeps zero-latency IRQs running. */
static inline nc_u32 nc_irq_lock(void) {
#if defined(__arm__) && !defined(NC_FW_MOCK)
    nc_u32 key, v = 0x20;
    __asm volatile("mrs %0, basepri\n\tmsr basepri_max, %1\n\tisb" : "=&r"(key) : "r"(v) : "memory");
    return key;
#else
    return 0;
#endif
}
static inline void nc_irq_unlock(nc_u32 key) {
#if defined(__arm__) && !defined(NC_FW_MOCK)
    __asm volatile("msr basepri, %0\n\tisb" ::"r"(key) : "memory");
#else
    (void)key;
#endif
}

static void nc_set_null(nc_jsv_t *v) { v->lo = 0; v->tag = NC_TAG_NULL; }
static void nc_set_int(nc_jsv_t *v, nc_i32 i) { v->lo = (nc_u32)i; v->tag = NC_TAG_INT; }
static void nc_cpy(nc_u8 *d, const nc_u8 *s, nc_u32 n) { while (n--) *d++ = *s++; }

/* ArrayBuffer argument i -> data pointer + length, or 0 if missing / not an ArrayBuffer.
 * optional: undefined / null / missing give an empty buffer (non-NULL pointer, len 0). */
static const nc_u8 *nc_ab(const nc_jsctx_t *c, nc_i32 i, nc_u32 *len, int optional) {
    static const nc_u8 empty[1] = { 0 };
    *len = 0;
    if (i >= c->argc) return optional ? empty : 0;
    const nc_jsv_t *v = &c->args[i];
    if (optional && (v->tag == NC_TAG_UNDEFINED || v->tag == NC_TAG_NULL)) return empty;
    if (!ncfw_isObject(v)) return 0;
    const nc_u8 *p = ncfw_arrayBuffer(v);
    if (!p) return 0;
    nc_u32 n = ncfw_arrayBufferLen(v);
    if (n > NC_MAX_BUF) return 0;
    *len = n;
    return p;
}

/* new ArrayBuffer(n) (n > 0) into *v; returns its data pointer or 0 (v released on failure) */
static nc_u8 *nc_new_ab(nc_jsv_t *v, void *vm, nc_u32 n) {
    ncfw_newArrayBuffer(v, vm, n);
    nc_u8 *p = ncfw_arrayBuffer(v);
    if (!p) { ncfw_JsValueDtor(v); nc_set_null(v); }
    return p;
}

NC_EXPORT void gxws_x25519(nc_jsv_t *ret, const nc_jsctx_t *c) {
    nc_set_null(ret);
    nc_u32 lk, lu;
    const nc_u8 *k = nc_ab(c, 0, &lk, 0);
    const nc_u8 *u = nc_ab(c, 1, &lu, 0);
    if (!k || !u || lk != 32 || lu != 32) return;
    nc_u8 sk[32], pu[32], out[32];
    nc_cpy(sk, k, 32);
    nc_cpy(pu, u, 32);
    int r = nc_x25519(out, sk, pu);
    nc_wipe(sk, sizeof sk);
    if (r == 0) {
        nc_jsv_t v;
        nc_u8 *p = nc_new_ab(&v, c->vm, 32);
        if (p) { nc_cpy(p, out, 32); *ret = v; }
    }
    nc_wipe(out, sizeof out);
}

/* shared argument parsing for seal/open: key(32), nonce(12), ad(optional), data */
static int nc_gcm_args(const nc_jsctx_t *c, nc_u8 key[32], nc_u8 nonce[12], nc_u32 *adlen, nc_u32 *dlen) {
    nc_u32 lk, ln;
    const nc_u8 *k = nc_ab(c, 0, &lk, 0);
    const nc_u8 *n = nc_ab(c, 1, &ln, 0);
    const nc_u8 *a = nc_ab(c, 2, adlen, 1);
    const nc_u8 *d = nc_ab(c, 3, dlen, 0);
    if (!k || !n || !a || !d || lk != 32 || ln != 12) return -1;
    nc_cpy(key, k, 32);
    nc_cpy(nonce, n, 12);
    return 0;
}

NC_EXPORT void gxws_aesgcm_seal(nc_jsv_t *ret, const nc_jsctx_t *c) {
    nc_set_null(ret);
    nc_u8 key[32], nonce[12];
    nc_u32 al, pl;
    if (nc_gcm_args(c, key, nonce, &al, &pl)) return;
    nc_jsv_t v;
    nc_u8 *o = nc_new_ab(&v, c->vm, pl + 16);
    if (o) {
        /* re-read the input pointers after the allocation (QuickJS does not move objects and the
         * arguments are rooted by the caller, but this keeps us independent of that detail) */
        nc_u32 a2, p2;
        const nc_u8 *ad = nc_ab(c, 2, &a2, 1);
        const nc_u8 *pt = nc_ab(c, 3, &p2, 0);
        if (ad && pt && a2 == al && p2 == pl) {
            nc_aes256gcm_seal(o, key, nonce, ad, al, pt, pl);
            *ret = v;
        } else {
            ncfw_JsValueDtor(&v);
        }
    }
    nc_wipe(key, sizeof key);
}

NC_EXPORT void gxws_aesgcm_open(nc_jsv_t *ret, const nc_jsctx_t *c) {
    nc_set_null(ret);
    nc_u8 key[32], nonce[12];
    nc_u32 al, cl;
    if (nc_gcm_args(c, key, nonce, &al, &cl) || cl < 16) { nc_wipe(key, sizeof key); return; }
    nc_u32 pl = cl - 16;
    nc_jsv_t v;
    nc_u8 dummy[1];
    nc_u8 *o = pl ? nc_new_ab(&v, c->vm, pl) : dummy;
    if (o) {
        nc_u32 a2, c2;
        const nc_u8 *ad = nc_ab(c, 2, &a2, 1);
        const nc_u8 *ct = nc_ab(c, 3, &c2, 0);
        int ok = ad && ct && a2 == al && c2 == cl && nc_aes256gcm_open(o, key, nonce, ad, al, ct, cl) == 0;
        if (pl) {
            if (ok) *ret = v;
            else ncfw_JsValueDtor(&v); /* contents already zeroed by nc_aes256gcm_open */
        } else if (ok) {
            nc_set_int(ret, 0);
        }
    }
    nc_wipe(key, sizeof key);
}

/* Fill p with n bytes of raw TRNG output. One 64-bit sample per locked
 * init/sample/deinit sequence, the exact sequence the firmware's own callers use
 * (e.g. 0x101ef32e, 0x10200ed8), with the sample's ready wait bounded. Continuous self-test:
 * reject an all-0 / all-1 sample or a sample equal to the previous one (stuck TRNG), or a ready
 * timeout -> -1 (JS gets null and falls back). The lock is held for at most one bounded sample. */
static int nc_trng_fill(nc_u8 *p, nc_u32 n) {
    nc_u32 plo = 0, phi = 0;
    int rc = 0;
    while (n) {
        nc_u32 lo = 0, hi = 0;
        nc_u32 key = nc_irq_lock();
        ncfw_se_trng_init();
        int to = ncfw_trng_sample(&lo, &hi);
        ncfw_se_trng_deinit();
        nc_irq_unlock(key);
        if (to) { rc = -1; break; }
        if ((lo == plo && hi == phi) || (lo == 0xffffffffu && hi == 0xffffffffu)) { rc = -1; break; }
        plo = lo; phi = hi;
        for (int i = 0; i < 8 && n; i++, n--) *p++ = (nc_u8)((i < 4 ? lo : hi) >> (8 * (i & 3)));
    }
    plo = phi = 0;
    return rc;
}

NC_EXPORT void gxws_trng(nc_jsv_t *ret, const nc_jsctx_t *c) {
    nc_set_null(ret);
    if (c->argc < 1) return;
    nc_i32 n = ncfw_toInt(&c->args[0]);
    if (n < 1 || n > NC_MAX_RANDOM) return;
    nc_jsv_t v;
    nc_u8 *o = nc_new_ab(&v, c->vm, (nc_u32)n);
    if (!o) return;
    if (nc_trng_fill(o, (nc_u32)n) == 0) *ret = v;
    else { nc_wipe(o, (nc_u32)n); ncfw_JsValueDtor(&v); }
}

static void nc_put_fn(const nc_jsv_t *o, const char *k, nc_jsfn_t fn) {
    nc_jsv_t v;
    ncfw_JsValueFromFn(&v, fn);
    ncfw_setPropertyCstr(o, k, &v);
    ncfw_JsValueDtor(&v);
}

/* Adds the crypto methods to an existing JS object (call from gxws_module_init after newObject).
 * obj is a gx::JsValue* (void* so that gxws.c's own jsv_t type can be passed without a cast). */
NC_EXPORT void gxws_crypto_register(const void *objv) {
    const nc_jsv_t *obj = (const nc_jsv_t *)objv;
    nc_put_fn(obj, "x25519", gxws_x25519);
    nc_put_fn(obj, "aesgcmSeal", gxws_aesgcm_seal);
    nc_put_fn(obj, "aesgcmOpen", gxws_aesgcm_open);
    nc_put_fn(obj, "random", gxws_trng);
    nc_gxstr_t s;
    nc_jsv_t v;
    ncfw_StringCstr(&s, "gxcrypto-0.1");
    ncfw_JsValueFromStr(&v, &s);
    ncfw_StringDtor(&s);
    ncfw_setPropertyCstr(obj, "cryptoVersion", &v);
    ncfw_JsValueDtor(&v);
}

/* Optional stand-alone module entry (JsModule::Data.require ABI: sret r0, vm r1), used when the
 * crypto blob is linked on its own (build.sh) or hooked as a separate module. */
#ifdef NC_STANDALONE_ENTRY
__attribute__((section(".text.entry")))
#endif
NC_EXPORT void gxcrypto_module_init(nc_jsv_t *ret, void *vm) {
    ncfw_newObject(ret, vm);
    gxws_crypto_register(ret);
}
