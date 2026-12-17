#!/bin/zsh
# usage: run_emu.sh <app-dir> <package-id> <log-file> <timeout-s> [done-regex]
# Builds a Glyphix app with `gx build`, runs glyphix-emu on it, waits until the log
# matches done-regex (default "LAB DONE|LAB FAIL") or the timeout, then kills ONLY
# the emulator PID it started. Pattern from the earlier resident_lab/run.sh.
set -u
HERE=${0:A:h}
APP=$1; PKG=$2; LOG=$3; TMO=${4:-60}; DONE=${5:-"LAB DONE|LAB FAIL"}
B=${GX_BIN:-<workspace>/toolchain/node_modules/@glyphix/cli-darwin-arm64/bin}
cd $APP || exit 2
PATH=$B:/opt/homebrew/bin:$PATH gx build -d generic-watch-368x448 -f > $LOG.build 2>&1
if grep -iE "error|fatal" $LOG.build; then echo "BUILD FAILED (see $LOG.build)"; exit 3; fi
IMG=$APP/.glyphix-work/image/generic-watch-368x448
DIST=$APP/.glyphix-work/dist/generic-watch-368x448/$PKG/bundle.pkg
# `gx emulate` normally creates the emulator image; we clone a skeleton from an earlier
# image (toolchain files only: global.pkg, fonts, surface, launcher) when it is missing.
TPL=${IMG_TEMPLATE:-${HERE:h:h:h:h}/third_party/glyphix-lab-image}
if [ ! -d $IMG ]; then
  mkdir -p $IMG/apps $IMG/data
  for f in font-faces fonts global.pkg surface; do cp -R $TPL/$f $IMG/; done
  cp $TPL/apps/emulator.launcher.pkg $IMG/apps/ 2>/dev/null
  printf '{\n  "apps": {\n    "%s": { "uri": "pkg://%s" },\n    "emulator.launcher": { "uri": "pkg://emulator.launcher" }\n  },\n  "dials": {}\n}\n' $PKG $PKG > $IMG/pkgs.db
fi
# PKG_ADD="assets/server.jsc=/path/server.jsc ..." adds files gx build leaves out (tools/pkg_add.py)
if [ -n "${PKG_ADD:-}" ] && [ -f "$DIST" ]; then
  python3 ${HERE:h:h:h}/tools/pkg_add.py $DIST $DIST ${=PKG_ADD} >> $LOG.build 2>&1 || { echo "PKG_ADD FAILED"; exit 4; }
fi
[ -f "$DIST" ] && cp $DIST $IMG/apps/$PKG.pkg
cd $IMG
# glyphix-emu has a stdin console ("quit" etc.) and exits on EOF, so feed it a FIFO
# that stays open (no writes) until we are done.
FIFO=$LOG.stdin; rm -f $FIFO; mkfifo $FIFO
$B/glyphix-emu --config pkgs.db --target $PKG --language en-US --width 368 --height 448 --dpi 284 \
  --font-size 28.0 --memory-profile 8192 --font-map font-faces --font-family sans-serif ${=EMU_FLAGS:-} < $FIFO > $LOG 2>&1 &
EMUPID=$!
exec 3>$FIFO
echo $EMUPID > $LOG.pid
end=$((SECONDS + TMO))
while [ $SECONDS -lt $end ]; do
  sleep 1
  if grep -qE "$DONE" $LOG 2>/dev/null; then sleep ${EXTRA_WAIT:-1}; break; fi
  kill -0 $EMUPID 2>/dev/null || break
done
kill $EMUPID 2>/dev/null
wait $EMUPID 2>/dev/null
exec 3>&-
rm -f $FIFO
sed -i '' 's/\x1b\[[0-9;]*m//g' $LOG
