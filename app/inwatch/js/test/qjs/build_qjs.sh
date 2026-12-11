#!/bin/zsh
# Builds test/qjs/build/qjsrun2021: QuickJS 2021-03-27 (the watch's engine version),
# compiled WITHOUT CONFIG_BIGNUM (BigInt undefined, like the watch), with harness.c.
# QJS2021_SRC must point at an unpacked quickjs-2021-03-27 source tree
# (https://bellard.org/quickjs/quickjs-2021-03-27.tar.xz).
set -e
H=${0:A:h}
SRC=${QJS2021_SRC:-${H:h:h:h:h:h}/third_party/quickjs-2021-03-27}
[ "$(cat $SRC/VERSION)" = "2021-03-27" ] || { echo "need QuickJS 2021-03-27 sources in QJS2021_SRC"; exit 2; }
mkdir -p $H/build
cc -O2 -w -D_GNU_SOURCE -DCONFIG_VERSION=\"2021-03-27\" -I$SRC \
  $SRC/quickjs.c $SRC/libregexp.c $SRC/libunicode.c $SRC/cutils.c $H/harness.c -lm -o $H/build/qjsrun2021
echo "built $H/build/qjsrun2021"
