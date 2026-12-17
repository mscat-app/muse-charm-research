#!/bin/zsh
# Builds the G11 lab as com.xfaith.woodenfish (the slot Muse uses) and prints the install command.
# Install = tools/install_watch.sh --pkg <printed path>; afterwards reinstall Muse with tools/install_watch.sh.
set -e
P=${0:A:h}; ROOT=${P:h:h:h}
B=$ROOT/toolchain/node_modules/@glyphix/cli-darwin-arm64/bin
cd $P
cp src/manifest.json /tmp/g11_manifest.$$.json
cp src/main/index.ux /tmp/g11_index.$$.ux
trap 'cp /tmp/g11_manifest.$$.json $P/src/manifest.json; cp /tmp/g11_index.$$.ux $P/src/main/index.ux; rm -f /tmp/g11_manifest.$$.json /tmp/g11_index.$$.ux' EXIT
# stage 5 targets (the Mac's echo server), e.g. G11_WS_URLS="ws://<LAN IP>:8767/g11,ws://<other IP>:8767/g11".
# Only in the built package, never in the source.
G11_WS_URLS=${G11_WS_URLS:-} python3 - <<'PY'
import json, os
p = 'src/main/index.ux'; s = open(p).read()
urls = [u.strip() for u in os.environ.get('G11_WS_URLS', '').split(',') if u.strip()]
assert all(u.startswith(('ws://', 'wss://')) for u in urls), 'G11_WS_URLS: ws:// or wss:// only'
s = s.replace('const WS_URLS = [] // filled by build_for_watch.sh', 'const WS_URLS = ' + json.dumps(urls), 1)
open(p, 'w').write(s)
print('stage 5 URLs:', len(urls))
PY
python3 - <<PY
import json; p='src/manifest.json'; m=json.load(open(p))
m['package']='com.xfaith.woodenfish'; m['versionName']='9.1.1'; m['versionCode']=911
json.dump(m, open(p,'w'), indent=2)
PY
PATH=$B:/opt/homebrew/bin:$PATH gx build -d generic-watch-368x448 -f >/dev/null
OUT=$P/.glyphix-work/dist/generic-watch-368x448/com.xfaith.woodenfish/bundle.pkg
echo "built $OUT ($(stat -f %z $OUT) bytes)"
echo "install: ${P:h:h}/tools/install_watch.sh --pkg $OUT"
