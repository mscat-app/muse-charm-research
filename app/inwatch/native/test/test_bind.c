/* Host test of the JS binding glue in crypto_bind.c against a mock of the firmware's Glyphix
 * JsValue/ArrayBuffer API and of the TRNG HAL. Checks argument validation, return shapes,
 * ownership (no leaked / double-freed ArrayBuffers) and the TRNG call sequence.
 * Build: clang -DNC_FW_MOCK -fsanitize=address,undefined test/test_bind.c */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../crypto_bind.c"

/* ---- mock JS heap: lo = object index, tag -1 = object ---- */
enum { K_FREE, K_OBJ, K_AB, K_FN, K_STR };
typedef struct { int kind, refs; unsigned char *data; unsigned len; nc_jsfn_t fn; char name[16][24]; nc_jsv_t val[16]; int nprops; } mobj;
static mobj H[4096];
static int nobj = 1, pending_exc = 0, zero_len_alloc = 0, live_ab = 0;
static int new_obj(int kind) { int i = nobj++; memset(&H[i], 0, sizeof H[i]); H[i].kind = kind; H[i].refs = 1; return i; }
static mobj *get(const nc_jsv_t *v) { return (v->tag == -1 && v->lo > 0 && (int)v->lo < nobj && H[v->lo].kind != K_FREE) ? &H[v->lo] : 0; }

void ncfw_newObject(nc_jsv_t *ret, void *vm) { (void)vm; ret->lo = new_obj(K_OBJ); ret->tag = -1; }
int ncfw_setPropertyCstr(const nc_jsv_t *obj, const char *name, nc_jsv_t *val) {
    mobj *o = get(obj);
    if (!o || o->nprops >= 16) return -1;
    snprintf(o->name[o->nprops], 24, "%s", name);
    o->val[o->nprops] = *val;
    mobj *x = get(val); if (x) x->refs++; /* property holds a reference; caller still owns *val */
    o->nprops++;
    return 0;
}
void ncfw_JsValueFromFn(nc_jsv_t *self, nc_jsfn_t fn) { int i = new_obj(K_FN); H[i].fn = fn; self->lo = i; self->tag = -1; }
void ncfw_JsValueFromStr(nc_jsv_t *self, const nc_gxstr_t *s) {
    int i = new_obj(K_STR); H[i].len = s->d->len; H[i].data = (unsigned char *)strdup(s->d->data); self->lo = i; self->tag = -1;
}
void ncfw_JsValueDtor(nc_jsv_t *self) {
    mobj *o = get(self);
    if (!o) return;
    if (--o->refs == 0) {
        if (o->kind == K_AB) live_ab--;
        free(o->data); o->data = 0; o->kind = K_FREE;
    }
}
nc_i32 ncfw_toInt(const nc_jsv_t *v) { return v->tag == 0 ? (nc_i32)v->lo : 0; }
int ncfw_isObject(const nc_jsv_t *v) { return v->tag == -1; }
nc_u8 *ncfw_arrayBuffer(const nc_jsv_t *v) { mobj *o = get(v); if (!o || o->kind != K_AB) { pending_exc = 1; return 0; } return o->data; }
nc_u32 ncfw_arrayBufferLen(const nc_jsv_t *v) { mobj *o = get(v); if (!o || o->kind != K_AB) { pending_exc = 1; return 0; } return o->len; }
void ncfw_newArrayBuffer(nc_jsv_t *ret, void *vm, nc_u32 n) {
    (void)vm;
    if (n == 0) zero_len_alloc++;
    int i = new_obj(K_AB); H[i].len = n; H[i].data = malloc(n ? n : 1); memset(H[i].data, 0xcc, n ? n : 1);
    live_ab++; ret->lo = i; ret->tag = -1;
}
void ncfw_StringCstr(nc_gxstr_t *self, const char *s) {
    size_t n = strlen(s); self->d = malloc(sizeof(nc_gxstrdata_t) + n); self->d->ref = 1; self->d->len = (nc_u32)n; memcpy(self->d->data, s, n + 1);
}
void ncfw_StringDtor(nc_gxstr_t *self) { free(self->d); self->d = 0; }

/* ---- mock TRNG ---- */
static int trng_state = 0, trng_inits = 0, trng_gets = 0, trng_deinits = 0, trng_seq_err = 0, trng_stuck_after = -1, trng_never_ready = 0;
static unsigned long long trng_x = 0x0123456789abcdefULL;
int ncfw_se_trng_init(void) { if (trng_state != 0) trng_seq_err++; trng_state = 1; trng_inits++; return 0; }
int ncfw_trng_sample(nc_u32 *lo, nc_u32 *hi) {
    if (trng_state != 1) trng_seq_err++;
    trng_state = 2; trng_gets++;
    if (trng_never_ready) return -1; /* the bounded ready wait timed out */
    if (trng_stuck_after < 0 || trng_gets <= trng_stuck_after) { trng_x ^= trng_x << 13; trng_x ^= trng_x >> 7; trng_x ^= trng_x << 17; }
    *lo = (nc_u32)trng_x; *hi = (nc_u32)(trng_x >> 32);
    return 0;
}
int ncfw_se_trng_deinit(void) { if (trng_state != 2) trng_seq_err++; trng_state = 0; trng_deinits++; return 0; }

/* ---- helpers ---- */
static int fails = 0, passes = 0;
static void ok(const char *n, int c) { if (c) passes++; else { fails++; printf("FAIL %s\n", n); } }
static nc_jsv_t ab(const char *hex) {
    nc_jsv_t v; size_t n = strlen(hex) / 2;
    ncfw_newArrayBuffer(&v, 0, (nc_u32)n);
    for (size_t i = 0; i < n; i++) { unsigned x; sscanf(hex + 2 * i, "%2x", &x); H[v.lo].data[i] = (unsigned char)x; }
    return v;
}
static nc_jsv_t abraw(const unsigned char *p, unsigned n) { nc_jsv_t v; ncfw_newArrayBuffer(&v, 0, n); memcpy(H[v.lo].data, p, n); return v; }
static nc_jsv_t I(int i) { nc_jsv_t v = { (nc_u32)i, 0 }; return v; }
static const nc_jsv_t UNDEF = { 0, 3 }, NUL = { 0, 2 };
static nc_jsfn_t method(nc_jsv_t obj, const char *name) {
    mobj *o = get(&obj);
    for (int i = 0; i < o->nprops; i++) if (!strcmp(o->name[i], name)) { mobj *f = get(&o->val[i]); return f && f->kind == K_FN ? f->fn : 0; }
    return 0;
}
static nc_jsv_t call(nc_jsfn_t fn, int argc, const nc_jsv_t *args) {
    nc_jsctx_t c; memset(&c, 0, sizeof c); c.vm = (void *)1; c.args = args; c.argc = argc;
    nc_jsv_t r = { 0xdead, 99 };
    fn(&r, &c);
    return r;
}
static int is_ab(nc_jsv_t v, unsigned len) { mobj *o = get(&v); return o && o->kind == K_AB && o->len == len; }
static int is_null(nc_jsv_t v) { return v.tag == 2; }
static int hexeq(nc_jsv_t v, const char *hex) {
    mobj *o = get(&v); if (!o || o->kind != K_AB || o->len != strlen(hex) / 2) return 0;
    for (unsigned i = 0; i < o->len; i++) { unsigned x; sscanf(hex + 2 * i, "%2x", &x); if (o->data[i] != x) return 0; }
    return 1;
}
static void drop(nc_jsv_t *v) { ncfw_JsValueDtor(v); }

int main(void) {
    nc_jsv_t mod;
    gxcrypto_module_init(&mod, (void *)1);
    nc_jsfn_t X = method(mod, "x25519"), S = method(mod, "aesgcmSeal"), O = method(mod, "aesgcmOpen"), R = method(mod, "random");
    ok("register: 4 methods", X && S && O && R);
    {
        mobj *o = get(&mod); int found = 0;
        for (int i = 0; i < o->nprops; i++) if (!strcmp(o->name[i], "cryptoVersion")) { mobj *s = get(&o->val[i]); found = s && !strcmp((char *)s->data, "gxcrypto-0.1"); }
        ok("register: cryptoVersion", found);
    }
    int base_live = live_ab;

    /* x25519 */
    nc_jsv_t a[4];
    a[0] = ab("77076d0a7318a57d3c16c17251b26645df4c2f87ebc0992ab177fba51db92c2a");
    a[1] = ab("de9edb7d7b7dc1b4d35b61c2ece435373f8343c85b78674dadfc7e146f882b4f");
    nc_jsv_t r = call(X, 2, a);
    ok("x25519 rfc7748 6.1", hexeq(r, "4a5d9d5ba4ce2de1728e3bf480350f25e07e21c947d19e3376f09b3c1e161742"));
    drop(&r);
    ok("x25519 argc<2 -> null", is_null(call(X, 1, a)));
    nc_jsv_t short31 = ab("00112233445566778899aabbccddeeff00112233445566778899aabbccddee"), keep1 = a[1];
    a[1] = short31; ok("x25519 31-byte point -> null", is_null(call(X, 2, a))); a[1] = keep1;
    nc_jsv_t zero = ab("0000000000000000000000000000000000000000000000000000000000000000");
    a[1] = zero; ok("x25519 low-order point -> null", is_null(call(X, 2, a))); a[1] = keep1;
    a[1] = I(5); ok("x25519 int arg -> null, no exception", is_null(call(X, 2, a)) && !pending_exc); a[1] = keep1;
    a[1] = mod; ok("x25519 non-AB object -> null (pending TypeError in real QuickJS)", is_null(call(X, 2, a)) && pending_exc); a[1] = keep1;
    pending_exc = 0;
    drop(&a[0]); drop(&a[1]); drop(&short31); drop(&zero);
    ok("x25519: no leaked ArrayBuffers", live_ab == base_live);

    /* AES-GCM: GCM spec test case 16 */
    nc_jsv_t g[4];
    g[0] = ab("feffe9928665731c6d6a8f9467308308feffe9928665731c6d6a8f9467308308");
    g[1] = ab("cafebabefacedbaddecaf888");
    g[2] = ab("feedfacedeadbeeffeedfacedeadbeefabaddad2");
    g[3] = ab("d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a721c3c0c95956809532fcf0e2449a6b525b16aedf5aa0de657ba637b39");
    nc_jsv_t ct = call(S, 4, g);
    ok("seal tc16", hexeq(ct, "522dc1f099567d07f47f37a32a84427d643a8cdcbfe5c0c97598a2bd2555d1aa8cb08e48590dbb3da7b08b1056828838c5f61e6393ba7a0abcc9f66276fc6ece0f4e1768cddf8853bb2d551b"));
    nc_jsv_t pt3 = g[3]; g[3] = ct;
    nc_jsv_t pt = call(O, 4, g);
    ok("open tc16", hexeq(pt, "d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a721c3c0c95956809532fcf0e2449a6b525b16aedf5aa0de657ba637b39"));
    drop(&pt);
    H[ct.lo].data[3] ^= 0x40;
    int before = live_ab;
    ok("open tampered -> null", is_null(call(O, 4, g)));
    ok("open tampered: output ArrayBuffer released", live_ab == before);
    H[ct.lo].data[3] ^= 0x40;
    nc_jsv_t ad = g[2]; g[2] = UNDEF;
    ok("open with AD missing -> null", is_null(call(O, 4, g)));
    g[2] = ad;
    nc_jsv_t ct3 = call(O, 3, g); ok("open argc 3 -> null", is_null(ct3));
    drop(&ct); g[3] = pt3;
    /* AD: undefined == null == empty ArrayBuffer == missing-arg-not-allowed */
    nc_jsv_t emptyab; ncfw_newArrayBuffer(&emptyab, 0, 0); zero_len_alloc = 0;
    g[2] = UNDEF; nc_jsv_t c1 = call(S, 4, g);
    g[2] = NUL; nc_jsv_t c2 = call(S, 4, g);
    g[2] = emptyab; nc_jsv_t c3 = call(S, 4, g);
    ok("AD undefined/null/empty equivalent", is_ab(c1, 76) && !memcmp(H[c1.lo].data, H[c2.lo].data, 76) && !memcmp(H[c1.lo].data, H[c3.lo].data, 76));
    drop(&c1); drop(&c2); drop(&c3); g[2] = ad;
    /* empty plaintext: seal -> 16-byte tag; open -> number 0, no zero-length allocation */
    nc_jsv_t e3 = g[3]; g[3] = emptyab;
    nc_jsv_t tag = call(S, 4, g);
    ok("seal empty pt -> 16 bytes", is_ab(tag, 16));
    g[3] = tag; nc_jsv_t z = call(O, 4, g);
    ok("open empty pt -> int 0", z.tag == 0 && z.lo == 0 && zero_len_alloc == 0);
    H[tag.lo].data[0] ^= 1; ok("open empty pt tampered -> null", is_null(call(O, 4, g)));
    drop(&tag); g[3] = e3;
    nc_jsv_t k0 = g[0]; g[0] = g[1]; ok("seal 12-byte key -> null", is_null(call(S, 4, g))); g[0] = k0;
    nc_jsv_t n0 = g[1]; g[1] = k0; ok("seal 32-byte nonce -> null", is_null(call(S, 4, g))); g[1] = n0;
    /* random sizes round trip against the host core */
    for (unsigned n = 0; n < 300; n += 37) {
        unsigned char buf[400]; for (unsigned i = 0; i < n; i++) buf[i] = (unsigned char)(i * 7 + n);
        nc_jsv_t p = abraw(buf, n ? n : 0); nc_jsv_t sv = g[3]; g[3] = p;
        nc_jsv_t c = call(S, 4, g);
        unsigned char ref[420]; nc_aes256gcm_seal(ref, H[g[0].lo].data, H[g[1].lo].data, H[g[2].lo].data, 20, buf, n);
        ok("seal == core", is_ab(c, n + 16) && !memcmp(H[c.lo].data, ref, n + 16));
        g[3] = c; nc_jsv_t d = call(O, 4, g);
        ok("open == plaintext", n ? (is_ab(d, n) && !memcmp(H[d.lo].data, buf, n)) : (d.tag == 0));
        if (n) drop(&d);
        drop(&c); drop(&p); g[3] = sv;
    }
    for (int i = 0; i < 4; i++) drop(&g[i]);
    drop(&emptyab);
    ok("gcm: no leaked ArrayBuffers", live_ab == base_live);

    /* random() */
    int sizes[] = { 1, 7, 8, 9, 32, 4096 };
    for (int s = 0; s < 6; s++) {
        int n = sizes[s], i0 = trng_inits, g0 = trng_gets, d0 = trng_deinits;
        nc_jsv_t arg = I(n), rv = call(R, 1, &arg);
        int calls = (n + 7) / 8;
        ok("random length", is_ab(rv, (unsigned)n));
        ok("random: one init/get/deinit per 8 bytes", trng_inits - i0 == calls && trng_gets - g0 == calls && trng_deinits - d0 == calls && trng_seq_err == 0);
        drop(&rv);
    }
    nc_jsv_t bad[] = { I(0), I(-1), I(4097) };
    for (int i = 0; i < 3; i++) ok("random bad n -> null", is_null(call(R, 1, &bad[i])));
    ok("random argc 0 -> null", is_null(call(R, 0, bad)));
    trng_stuck_after = trng_gets + 2;
    { nc_jsv_t arg = I(64); before = live_ab; ok("random stuck TRNG -> null", is_null(call(R, 1, &arg)) && live_ab == before); }
    trng_stuck_after = -1;
    trng_never_ready = 1;
    { nc_jsv_t arg = I(16); before = live_ab; int d0 = trng_deinits;
      ok("random TRNG never ready -> null, deinit still called, buffer released",
         is_null(call(R, 1, &arg)) && live_ab == before && trng_deinits == d0 + 1 && trng_state == 0); }
    trng_never_ready = 0;
    ok("random: no leaked ArrayBuffers", live_ab == base_live);
    ok("trng sequence never interleaved", trng_seq_err == 0 && trng_state == 0);

    printf("test_bind: %d passed, %d failed\n", passes, fails);
    return fails ? 1 : 0;
}
