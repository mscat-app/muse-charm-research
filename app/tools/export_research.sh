#!/bin/bash
# Copies the app into the publishable research folder, leaving out what must
# not be shared (character photos and sprites made from them, Apple voice
# clips, build output) and replacing this Mac's own settings with placeholders.
#   tools/export_research.sh [research dir]
set -euo pipefail
APP=$(cd "$(dirname "$0")/.." && pwd)
R=${1:-$(dirname "$APP")/muse-charm-research}
mkdir -p "$R/app"
rsync -a --delete --delete-excluded \
  --exclude 'tools/photos' --exclude 'tools/voice_samples' --exclude 'tools/*.png' \
  --exclude 'tools/draw_sheep.py' \
  --exclude 'src/assets/muse' --exclude 'src/assets/voice' --exclude 'src/assets/voice.json' \
  --exclude 'src/assets/sprites.json' --exclude 'src/assets/icon.png' --exclude 'src/main/index.ux' \
  --exclude 'build' --exclude '.glyphix-work' --exclude 'dist' --exclude '*.pkg' \
  --exclude '__pycache__' --exclude '.DS_Store' \
  --exclude 'logic/cloud.local.json' --exclude 'node_modules' --exclude '.wrangler' --exclude '.dev.vars' \
  --exclude 'logic/inwatch.local.json' --exclude '.venv' --exclude 'inwatch/js/test/qjs/build' \
  --exclude 'inwatch/recovery/host/run' --exclude 'inwatch/recovery/host/logs' \
  --exclude 'inwatch/js/test/e2e/build' --exclude 'inwatch/js/test/qjs/src' --exclude 'inwatch/native/build' \
  "$APP/" "$R/app/"
# this Mac's settings -> placeholders
sed -i '' -E "s#^const RELAYS = \[.*\]#const RELAYS = ['http://YOUR-MAC-LAN-IP:8765', 'http://YOUR-MAC-TAILSCALE-IP:8765']#" "$R/app/logic/life.js"
sed -i '' -E 's#^PY=\$\{MUSE_PY:-[^}]*\}#PY=${MUSE_PY:-python3}#' "$R/app/tools/install_watch.sh"
# nothing personal may remain
PAT='/Us''ers/|/priv''ate/tmp|192[.]168[.]|100[.](6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])[.][0-9]+[.][0-9]+|mgst''_[A-Za-z0-9_-]{20}'
if grep -rn -E "$PAT" "$R" --exclude-dir=.git; then
  echo "!! personal data left in the export (see above)"; exit 1
fi
# this watch's own identifiers live in a private pattern file, never in this script
PRIV=${MUSE_PRIVATE_PATTERNS:-$(dirname "$APP")/research_private/export_patterns.txt}
if [ -f "$PRIV" ] && grep -rn -E -f "$PRIV" "$R" --exclude-dir=.git; then
  echo "!! device-specific data left in the export (see above)"; exit 1
fi
echo "exported to $R"
