#!/bin/zsh
# Builds the gating probe as com.xfaith.woodenfish (the slot Muse uses) and prints
# the install command. Install = tools/install_watch.sh --pkg <printed path>;
# afterwards reinstall Muse with tools/install_watch.sh.
set -e
P=${0:A:h}; ROOT=${P:h:h:h}
B=$ROOT/toolchain/node_modules/@glyphix/cli-darwin-arm64/bin
cd $P
cp src/manifest.json /tmp/probe_manifest.$$.json
trap 'cp /tmp/probe_manifest.$$.json $P/src/manifest.json; rm -f /tmp/probe_manifest.$$.json' EXIT
python3 - <<PY
import json; p='src/manifest.json'; m=json.load(open(p))
m['package']='com.xfaith.woodenfish'; m['versionName']='9.0.1'; m['versionCode']=901
json.dump(m, open(p,'w'), indent=2)
PY
PATH=$B:/opt/homebrew/bin:$PATH gx build -d generic-watch-368x448 -f >/dev/null
OUT=$P/.glyphix-work/dist/generic-watch-368x448/com.xfaith.woodenfish/bundle.pkg
echo "built $OUT ($(stat -f %z $OUT) bytes)"
echo "install: ${P:h:h}/tools/install_watch.sh --pkg $OUT"
