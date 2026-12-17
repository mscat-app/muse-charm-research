#!/bin/zsh
# usage: tools/build_phone_route.sh 9.1.0 910
# Builds the watch app for route A (Muse on the phone): the watch app without museDirect, plus
# assets/server.jsc = inwatch/js/dist/musedirect.iife.js + phone/muse_phone_tail.js (run by WearPro).
# Output: $MUSE_PRIVATE_OUT/muse_inwatch_<ver>.pkg (chmod 600). Restores the sources after.
set -e
V=$1; C=$2; cd "$(dirname $0)/.."
ROOT=$PWD; G=${MUSE_PRIVATE_OUT:?set MUSE_PRIVATE_OUT to a folder that is never published}
B=$(mktemp -d); cp src/manifest.json $B/manifest.orig.json; cp src/main/index.ux $B/index.orig.ux
restore() { cp $B/manifest.orig.json src/manifest.json; cp $B/index.orig.ux src/main/index.ux; rm -f logic/inwatch.local.json }
trap restore EXIT
(cd inwatch/js && node tools/bundle.mjs >/dev/null)
mkdir -p phone/build; cat inwatch/js/dist/musedirect.iife.js phone/muse_phone_tail.js > phone/build/muse_phone.js
python3 - $V $C <<'PY'
import json,sys
m=json.load(open('src/manifest.json')); m['package']='com.xfaith.woodenfish'; m['versionName']=sys.argv[1]; m['versionCode']=int(sys.argv[2])
json.dump(m,open('src/manifest.json','w'),ensure_ascii=False,indent=2)
json.dump({"enabled":True,"phone":True},open('logic/inwatch.local.json','w'))
PY
PY=<workspace>/venv-tools/bin/python; [ -x $PY ] || PY=python3
$PY tools/gen_ux.py . | tail -3 || exit 4
PATH=$ROOT/../toolchain/node_modules/@glyphix/cli-darwin-arm64/bin:/opt/homebrew/bin:$PATH gx build -d generic-watch-368x448 -f > $B/build.log 2>&1
if grep -qiE 'error|fatal' $B/build.log; then cat $B/build.log | tail -20; echo BUILD FAILED; exit 3; fi
python3 tools/pkg_add.py ./.glyphix-work/dist/generic-watch-368x448/com.xfaith.woodenfish/bundle.pkg $G/muse_inwatch_$V.pkg assets/server.jsc=phone/build/muse_phone.js
cp src/main/index.ux $G/muse_inwatch_$V.index.ux; chmod 600 $G/muse_inwatch_$V.*
ls -l $G/muse_inwatch_$V.pkg
