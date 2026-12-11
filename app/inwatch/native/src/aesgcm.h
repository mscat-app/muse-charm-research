#ifndef NC_AESGCM_H
#define NC_AESGCM_H
#include "nc_types.h"

/* One-shot AES-256-GCM with a 96-bit nonce and a 128-bit tag (NIST SP 800-38D).
 *
 * seal: out[0..ptlen) = ciphertext, out[ptlen..ptlen+16) = tag. out may equal pt (in place),
 *       otherwise it must not overlap pt.
 * open: ct is ciphertext||tag (ctlen >= 16). On success writes ctlen-16 plaintext bytes to out
 *       and returns 0. On tag mismatch returns -1 and zero-fills out[0..ctlen-16).
 *       out may equal ct (in place), otherwise it must not overlap ct.
 * ad/pt may be NULL when their length is 0. Stack use: ~0.6 KB. No heap, no globals. */
NC_API void nc_aes256gcm_seal(nc_u8 *out, const nc_u8 key[32], const nc_u8 nonce[12],
                              const nc_u8 *ad, nc_u32 adlen, const nc_u8 *pt, nc_u32 ptlen);
NC_API int nc_aes256gcm_open(nc_u8 *out, const nc_u8 key[32], const nc_u8 nonce[12],
                             const nc_u8 *ad, nc_u32 adlen, const nc_u8 *ct, nc_u32 ctlen);

/* Raw AES-256 block encryption (exposed for the known-answer tests). */
NC_API void nc_aes256_encrypt_block(nc_u8 out[16], const nc_u8 key[32], const nc_u8 in[16]);

#endif
