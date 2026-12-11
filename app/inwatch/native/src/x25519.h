#ifndef NC_X25519_H
#define NC_X25519_H
#include "nc_types.h"

/* RFC 7748 X25519. scalar is clamped internally; the top bit of point is ignored.
 * out may alias scalar or point. Returns 0, or -1 if the result is all zeros
 * (low-order / small-subgroup peer point; out is still written, as zeros). */
NC_API int nc_x25519(nc_u8 out[32], const nc_u8 scalar[32], const nc_u8 point[32]);

/* out = X25519(scalar, 9) */
NC_API int nc_x25519_base(nc_u8 out[32], const nc_u8 scalar[32]);

#endif
