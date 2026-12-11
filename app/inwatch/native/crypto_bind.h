/* crypto_bind.h - entry points exported by crypto_bind.c (see that file for the JS API).
 * The JsValue / JsCallContext parameters are passed as void* so this header can be used with
 * gxws.c's own jsv_t/jsctx_t types. ABI: void fn(JsValue *sret, const JsCallContext *ctx). */
#ifndef GXWS_CRYPTO_BIND_H
#define GXWS_CRYPTO_BIND_H
void gxws_x25519(void *ret, const void *ctx);       /* x25519(scalar32, point32) */
void gxws_aesgcm_seal(void *ret, const void *ctx);  /* aesgcmSeal(key32, nonce12, ad, pt) */
void gxws_aesgcm_open(void *ret, const void *ctx);  /* aesgcmOpen(key32, nonce12, ad, ct) */
void gxws_trng(void *ret, const void *ctx);         /* random(n) */
void gxws_crypto_register(const void *obj);         /* adds the 4 methods + cryptoVersion to obj */
void gxcrypto_module_init(void *ret, void *vm);     /* stand-alone module: newObject + register */
#endif
