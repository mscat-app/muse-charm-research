/* Cortex-M33 benchmark entry (linked by minilink, executed under unicorn by tools/bench_m33.py).
 * io layout: [0,32) key/scalar  [32,64) nonce(12)/point  [64,96) ad  [256,256+n) input  [4096,...) output */
#define NC_API static __attribute__((unused))
#include "../src/x25519.c"
#include "../src/aesgcm.c"

__attribute__((used, section(".text.entry")))
int bench_entry(int which, nc_u8 *io, nc_u32 n) {
    switch (which) {
    case 0: return nc_x25519(io + 4096, io, io + 32);
    case 1: nc_aes256gcm_seal(io + 4096, io, io + 32, io + 64, 32, io + 256, n); return 0;
    case 2: return nc_aes256gcm_open(io + 4096, io, io + 32, io + 64, 32, io + 256, n);
    default: return -99;
    }
}
