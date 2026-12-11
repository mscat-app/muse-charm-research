/*
 * nc_types.h - freestanding integer types for the native crypto (no libc headers).
 * Works for the host (clang, LP64) and for thumbv8m.main (ILP32).
 * License: CC0-1.0 / public domain (written for this project).
 */
#ifndef NC_TYPES_H
#define NC_TYPES_H

typedef unsigned char nc_u8;
typedef unsigned short nc_u16;
typedef unsigned int nc_u32;
typedef int nc_i32;
typedef unsigned long long nc_u64;
typedef long long nc_i64;

#ifndef NC_API
#define NC_API
#endif

/* Best-effort wipe that the optimiser cannot drop. */
static inline void nc_wipe(void *p, nc_u32 n) {
    volatile nc_u8 *v = (volatile nc_u8 *)p;
    while (n--) *v++ = 0;
}

#endif
