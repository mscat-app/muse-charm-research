#!/bin/zsh
# Builds Muse and installs it on the watch in place of the built-in
# "Wooden Fish" app (package com.xfaith.woodenfish), so the watch's menu file
# never has to be edited. The original Wooden Fish package is kept in
# ../backup/system_2026-12-11/gui/pkgs/.
#
# Before running: on the watch, Settings > USB mode > 充電モード (Charging
# mode), then reconnect the cable.
#
# Usage: tools/install_watch.sh            build + install
#        tools/install_watch.sh --no-build install the last build
#        tools/install_watch.sh --pkg FILE  install another bundle.pkg in the same slot
#                                           (e.g. inwatch/probe_rpc; reinstall Muse afterwards)
set -e
APP=${0:A:h:h}
ROOT=${APP:h}
B=$ROOT/toolchain/node_modules/@glyphix/cli-darwin-arm64/bin
PY=${MUSE_PY:-python3}
PKG=com.xfaith.woodenfish
OUT=$APP/.glyphix-work/dist/generic-watch-368x448/$PKG/bundle.pkg

if [[ "$1" == "--pkg" ]]; then
  OUT=${2:A}; [[ -f $OUT ]] || { echo "no such pkg: $2"; exit 1; }
elif [[ "$1" != "--no-build" ]]; then
  cd $APP
  cp src/manifest.json /tmp/muse_manifest.$$.json
  trap 'cp /tmp/muse_manifest.$$.json $APP/src/manifest.json; rm -f /tmp/muse_manifest.$$.json' EXIT
  python3 - <<EOF
import json; p='src/manifest.json'; m=json.load(open(p))
m['package']='$PKG'; m['versionName']='9.0.0'; m['versionCode']=900
json.dump(m, open(p,'w'), ensure_ascii=False, indent=2)
EOF
  $PY -I tools/gen_ux.py . >/dev/null
  PATH=$B:/opt/homebrew/bin:$PATH gx build -d generic-watch-368x448 -f >/dev/null
  echo "built $(stat -f %z $OUT) bytes"
fi

# find the system partition (the one with gui/pkgs), exposing it if needed
sysvol() { for v in /Volumes/*(N); do [[ -f "$v/gui/pkgs/pkgs.db" ]] && { echo $v; return 0; }; done; return 0 }
V=$(sysvol)
if [[ -z "$V" ]]; then
  $PY -I $APP/tools/watch_at.py status
  $PY -I $APP/tools/watch_at.py expose 2>/dev/null || true
  for i in {1..20}; do V=$(sysvol); [[ -n "$V" ]] && break; sleep 1; done
fi
[[ -z "$V" ]] && { echo "watch system partition not found: set 充電モード and reconnect"; exit 1; }
echo "system partition: $V"

T="$V/gui/pkgs/$PKG.pkg"
cp $OUT "$T"; sync
cmp $OUT "$T" && echo "copied and verified"
rm -f "$V/gui/pkgs/._$PKG.pkg"
DISK=$(diskutil info "$V" | awk '/Part of Whole/{print $4}')
cd /; sync
for i in {1..8}; do diskutil eject $DISK >/dev/null 2>&1 && { echo "ejected $DISK"; break; }; sleep 3; done
echo "done: unplug the watch, restart it, and open 木魚"
