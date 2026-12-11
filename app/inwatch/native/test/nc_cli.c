/* Line-oriented driver used by diff_node.mjs (host only).
 *   x <scalar64hex> <point64hex>            -> <out64hex> | ZERO <out64hex>
 *   s <key> <nonce> <ad|-> <pt|->            -> <ct||tag hex>
 *   o <key> <nonce> <ad|-> <ct||tag>         -> <pt hex or "-"> | FAIL
 */
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include "../src/x25519.h"
#include "../src/aesgcm.h"

static size_t unhex(unsigned char *out, const char *h) {
    if (h[0] == '-') return 0;
    size_t n = strlen(h) / 2;
    for (size_t i = 0; i < n; i++) { unsigned v; sscanf(h + 2 * i, "%2x", &v); out[i] = (unsigned char)v; }
    return n;
}
static void phex(const unsigned char *p, size_t n) {
    if (!n) { fputc('-', stdout); return; }
    for (size_t i = 0; i < n; i++) printf("%02x", p[i]);
}

int main(void) {
    static char line[1 << 18];
    static char f[5][1 << 17];
    static unsigned char a[1 << 16], b[1 << 16], c[1 << 16], d[1 << 16], o[1 << 16];
    while (fgets(line, sizeof line, stdin)) {
        int n = sscanf(line, "%s %s %s %s %s", f[0], f[1], f[2], f[3], f[4]);
        if (n < 1) continue;
        if (f[0][0] == 'x' && n == 3) {
            unhex(a, f[1]); unhex(b, f[2]);
            int r = nc_x25519(o, a, b);
            if (r) printf("ZERO ");
            phex(o, 32);
        } else if (f[0][0] == 's' && n == 5) {
            unhex(a, f[1]); unhex(b, f[2]);
            size_t al = unhex(c, f[3]), pl = unhex(d, f[4]);
            nc_aes256gcm_seal(o, a, b, c, (unsigned)al, d, (unsigned)pl);
            phex(o, pl + 16);
        } else if (f[0][0] == 'o' && n == 5) {
            unhex(a, f[1]); unhex(b, f[2]);
            size_t al = unhex(c, f[3]), cl = unhex(d, f[4]);
            if (nc_aes256gcm_open(o, a, b, c, (unsigned)al, d, (unsigned)cl)) printf("FAIL");
            else phex(o, cl - 16);
        } else printf("ERR");
        putchar('\n');
        fflush(stdout);
    }
    return 0;
}
