#!/bin/bash
# Copies the app into the publishable research folder, leaving out what must
# not be shared (character photos and sprites made from them, Apple voice
# clips, build output, compiled programs, logs, backups, secrets) and replacing
# this Mac's own settings (addresses, home folder) with placeholders. Then it
# checks the copy for anything personal and stops if it finds some. Findings are
# shown masked (first 2 characters and the length, or only the kind), never in full.
#   tools/export_research.sh [research dir]
# It needs the private notes folder (MUSE_PRIVATE_DIR, next to the app by default). Two files there
# are read at run time and never copied: export_patterns.txt (this watch's own identifiers) and
# export_rewrites.txt (text that must be rewritten or left out). Private words are never written in
# this script, not even encoded, because this script is exported too.
set -euo pipefail
export LC_ALL=C
APP=$(cd "$(dirname "$0")/.." && pwd)
R=${1:-$(dirname "$APP")/muse-charm-research}
PRIVDIR=${MUSE_PRIVATE_DIR:-$(dirname "$APP")/private_notes}
PRIV=${MUSE_PRIVATE_PATTERNS:-$PRIVDIR/export_patterns.txt}
REW=${MUSE_PRIVATE_REWRITES:-}
if [ -z "$REW" ]; then
  for c in "$PRIVDIR/export_rewrites.txt" "$PRIVDIR"/*/export_rewrites.txt; do [ -f "$c" ] && { REW=$c; break; }; done
fi
if [ ! -f "$PRIV" ] || [ -z "$REW" ] || [ ! -f "$REW" ]; then
  echo "!! the private pattern file and the private rewrite file are needed (set MUSE_PRIVATE_DIR)"; exit 1
fi
MUSE_PN=$(basename "$PRIVDIR"); export MUSE_PN
[ ${#MUSE_PN} -ge 6 ] || { echo "!! the private folder name is too short to look for safely"; exit 1; }
mkdir -p "$R/app"
rsync -a --delete --delete-excluded \
  --exclude 'tools/photos' --exclude 'tools/voice_samples' --exclude 'tools/*.png' \
  --exclude 'tools/draw_sheep.py' \
  --exclude 'src/assets/muse' --exclude 'src/assets/voice' --exclude 'src/assets/voice.json' \
  --exclude 'src/assets/sprites.json' --exclude 'src/assets/icon.png' --exclude 'src/main/index.ux' \
  --exclude 'build' --exclude '.build' --exclude '.glyphix-work' --exclude 'dist' --exclude '*.pkg' \
  --exclude '__pycache__' --exclude '*.pyc' --exclude '.DS_Store' --exclude '.git' \
  --exclude 'logic/cloud.local.json' --exclude 'node_modules' --exclude '.wrangler' --exclude '.dev.vars' \
  --exclude 'logic/inwatch.local.json' --exclude '*.local.json' --exclude '.venv' --exclude 'inwatch/js/test/qjs/build' \
  --exclude 'inwatch/recovery/host/run' --exclude 'inwatch/recovery/host/logs' \
  --exclude 'inwatch/js/test/e2e/build' --exclude 'inwatch/js/test/qjs/src' --exclude 'inwatch/native/build' \
  --exclude 'phone/build' --exclude 'inwatch/js/dist' --exclude 'inwatch/js/lab/app/src/app.js' \
  --exclude '*.orig' --exclude '*.before*' --exclude '*.bak' --exclude '*~' --exclude '*.swp' \
  --exclude '*.log' --exclude '*.jsonl' --exclude '*.secret' --exclude '.musegadget' \
  --exclude 'APIConfig.json' --exclude 'identity.json' --exclude 'pairing.json' \
  --exclude '*.pem' --exclude '*.key' --exclude '*.p12' --exclude '.env' --exclude '.env.*' \
  --exclude 'tools/mac_snap/mac_snap' --exclude 'tools/mac_listen/mac_listen' \
  --exclude 'gadget/mac_setup/muse-setup-peripheral' \
  --exclude '*.apk' --exclude '*.idsig' --exclude '*.dex' --exclude '*.class' --exclude '*.jar' \
  --exclude '*.o' --exclude '*.a' --exclude '*.so' --exclude '*.dylib' --exclude '*.elf' --exclude '*.jsc' \
  --exclude '*.bin' --exclude '*.img' --exclude '*.ota' --exclude '*.zip' --exclude '*.tar' --exclude '*.gz' \
  --exclude '*.mp3' --exclude '*.wav' --exclude '*.m4a' --exclude '*.aac' --exclude '*.aiff' --exclude '*.caf' \
  --exclude '*.jpg' --exclude '*.jpeg' --exclude '*.heic' --exclude '*.gif' --exclude '*.webp' --exclude '*.mov' --exclude '*.mp4' \
  --exclude '*.dSYM' \
  --exclude 'phone/server_probe2.js' \
  --exclude 'tools/cut_sheet.py' --exclude 'tools/make_muse_v2.py' --exclude 'gadget/mac_setup/PAIRING_ja.md' \
  "$APP/" "$R/app/"

# compiled programs and other binary files that slipped past the names above
# (a compiled tool embeds the build machine's home path)
while IFS= read -r -d '' f; do
  kind=$(file -b "$f")
  case "$kind" in
    *Mach-O*|*ELF*|*PE32*|*"compiled Java"*|*Dalvik*|*"archive data"*|*"ar archive"*|*compressed*|*"image data"*|*JPEG*|*Audio*|*MPEG*|*RIFF*|*SQLite*)
      echo "left out (${kind%%,*}): ${f#"$R"/}"; rm -f "$f" ;;
  esac
done < <(find "$R/app" -type f -print0)
left=0
while IFS= read -r -d '' f; do
  if [ -s "$f" ] && [ "$(file -b --mime-encoding "$f")" = binary ]; then
    echo "!! binary file in the export: ${f#"$R"/}"; left=1
  fi
done < <(find "$R/app" -type f -print0)
[ "$left" = 0 ] || { echo "!! add it to the excludes above (or make sure it is ours and harmless)"; exit 1; }

# the private rewrite file: files to leave out (X) and literal rewrites (S, "- old" / "+ new").
# Each rewrite must still match, so a change in the source cannot let the old text through unseen.
MUSE_R="$R/app" perl -e '
  my ($rew) = @ARGV; open my $h, "<", $rew or die "!! cannot read the private rewrite file\n";
  my (%rules, @order, $file, $old); my $bad = 0;
  while (my $l = <$h>) { chomp $l;
    next if $l =~ /^\s*(?:#|$)/;
    if ($l =~ /^X (\S+)$/) { my $p = "$ENV{MUSE_R}/$1"; if (-e $p) { unlink $p or die "!! cannot remove (rule line $.)\n" } $file = undef; next }
    if ($l =~ /^S (\S+)$/) { $file = $1; push @order, $file unless $rules{$file}; $rules{$file} ||= []; next }
    if ($l =~ /^D /) { $file = undef; next }
    if (defined $file && $l =~ /^- (.+)$/) { $old = $1; next }
    if (defined $file && defined $old && $l =~ /^\+(?: (.*))?$/) { push @{$rules{$file}}, [$., $old, $1 // ""]; $old = undef; next }
    die "!! private rewrite file line $. is not understood\n";
  }
  for my $f (@order) {
    my $p = "$ENV{MUSE_R}/$f";
    open my $i, "<", $p or do { print "!! rewrite rules name a file that is not in the export (rule file line $rules{$f}[0][0])\n"; $bad = 1; next };
    local $/; my $s = <$i>; close $i;
    for my $r (@{$rules{$f}}) {
      my ($ln, $o, $n) = @$r; s/\\n/\n/g for $o, $n;
      my $c = 0; my $at = 0; my $out = "";
      while ((my $k = index($s, $o, $at)) >= 0) { $out .= substr($s, $at, $k - $at) . $n; $at = $k + length($o); $c++ }
      $s = $out . substr($s, $at);
      unless ($c) { print "!! private rewrite (rule file line $ln) did not match: the source changed, update the rule\n"; $bad = 1 }
    }
    open my $w, ">", $p or die; print $w $s; close $w;
  }
  exit $bad' "$REW" || { echo "!! private rewrites failed (see above)"; exit 1; }
find "$R/app" -mindepth 1 -type d -empty -delete

# names of private notes and work folders that the comments mention -> neutral words.
# Read from the private folder at run time; a name that is also a file or folder of the export is kept.
MUSE_NOTES=$(find "$PRIVDIR" -type f -name '*.md' -exec basename {} \; 2>/dev/null | sort -u | while IFS= read -r b; do
  [ ${#b} -ge 8 ] && [ -z "$(find "$R/app" -name "$b" -print -quit)" ] && printf '%s\n' "$b"; done || true)
MUSE_WORKDIRS=$(find "$PRIVDIR" -mindepth 1 -type d -exec basename {} \; 2>/dev/null | sort -u | grep -E '^[A-Z][A-Za-z0-9]?_[A-Za-z0-9_]+$' | while IFS= read -r b; do
  [ -z "$(find "$R/app" -type d -name "$b" -print -quit)" ] && printf '%s\n' "$b"; done || true)
export MUSE_NOTES MUSE_WORKDIRS

# this Mac's settings -> placeholders
sed -i '' -E "s#^const RELAYS = \[.*\]#const RELAYS = ['http://YOUR-MAC-LAN-IP:8765', 'http://YOUR-MAC-TAILSCALE-IP:8765']#" "$R/app/logic/life.js"
sed -i '' -E 's#^PY=\$\{MUSE_PY:-[^}]*\}#PY=${MUSE_PY:-python3}#' "$R/app/tools/install_watch.sh"
# every text file: home folders, temp folders, private addresses and the private notes folder. The patterns
# are written with [.], [U] and [e] so that this script, which is exported too, does not change its own lines.
# Test files get a loopback address instead, so the LAN checks they make still pass.
find "$R/app" -type f -print0 | xargs -0 perl -pi -e '
  BEGIN { $pn = quotemeta $ENV{MUSE_PN}; die "no private folder name\n" unless length $pn;
          @notes = map { quotemeta } grep { length } split /\n/, ($ENV{MUSE_NOTES} // "");
          @work = map { quotemeta } grep { length } split /\n/, ($ENV{MUSE_WORKDIRS} // "") }
  if ($ARGV ne $last) { $last = $ARGV; $t = ($ARGV =~ m{/tests?/|[.]test[.]|/test_[^/]*$}) ? 1 : 0 }
  s{/[U]sers/[^/\s"\x27`]+/Documents/DT_Ultra4_Muse/muse-app}{<project>}g;
  s{/[U]sers/[^/\s"\x27`]+/Documents/DT_Ultra4_Muse}{<workspace>}g;
  s{/[U]sers/[^/\s"\x27`]+}{~}g;
  s{(?:~|\$HOME)/Documents/DT_Ultra4_Mus[e]/muse-app}{<project>}g;
  s{(?:~|\$HOME)/Documents/DT_Ultra4_Mus[e]}{<workspace>}g;
  s{(?:/priv[a]te)?/tmp/claude-\d+/[^\s"\x27`)]*}{<tmp>}g;
  s{/priv[a]te/var/folders/[^\s"\x27`)]*}{<tmp>}g;
  s{/priv[a]te/tmp/}{/tmp/}g;
  # the private notes folder, its subfolders and the names of the notes in it
  s{\bG=\$ROOT/[.][.]/$pn[^\s;]*}{G=\${MUSE_PRIVATE_OUT:?set MUSE_PRIVATE_OUT to a folder that is never published}}g;
  s{(#\s*Output:\s*)$pn/\S*/}{$1\$MUSE_PRIVATE_OUT/}g;
  s{"$pn"((?:\s*/\s*"[^"]*")*)}{ my @p = $1 =~ /"([^"]*)"/g; my $l = @p ? $p[-1] : "";
    ($l =~ /[.](?!md$|txt$)\w+$/) ? "\"private_notes\" / \"$l\"" : "\"private_notes\"" }ge;
  s{(?:[.][.]/)*$pn((?:/(?:[.][.][.]|[\w.<>*-]+))*)/?}{ my $q = $1; my ($l) = $q =~ m{/([^/]+)$};
    (defined $l && $l =~ /[.](?!md$|txt$)\w+$/) ? "private_notes/$l" : "private_notes" }ge;
  for my $n (@notes) { s{(?<![\w.-])$n(?!\w)}{a private note}g }
  for my $n (@work) { s{(?<![\w.-])$n/[\w.<>*-]+}{a private log}g }
  # folders left in front of those words (a path, also one with {a,b} in it, then a slash) name the
  # private notes folder layout: the whole path becomes "private notes" / "a private log"
  s{(?:[\w.-]+/)*(?:[\w.-]*\{[^{}\s/]*\}[\w.-]*|[\w.-]+)/a[ ]private[ ]note}{private notes}g;
  s{(?:[\w.-]+/)*(?:[\w.-]*\{[^{}\s/]*\}[\w.-]*|[\w.-]+)/a[ ]private[ ]log}{a private log}g;
  s{(`?private[ ]notes`?)(?:(?:, |\xe3\x80\x81)\1)+}{$1}g;
  # an address split into strings ("A." + "B.C.D") is joined first, so that the rules below see it
  s{(?<=\d[.])(["\x27`])\s*\+\s*\1(?=\d)}{}g;
  if ($t) {
    s{(?<![\d.])(?:192[.]168|10[.]\d{1,3}|172[.](?:1[6-9]|2\d|3[01])|100[.](?:6[4-9]|[7-9]\d|1[01]\d|12[0-7]))[.]\d{1,3}[.](\d{1,3})(?![\d.]*\d)}{127.0.0.$1}g;
  } else {
    s{(?<![\d.])(?:192[.]168|10[.]\d{1,3}|172[.](?:1[6-9]|2\d|3[01]))[.]\d{1,3}[.]\d{1,3}(?![\d.]*\d)}{YOUR-MAC-LAN-IP}g;
    s{(?<![\d.])100[.](?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])[.]\d{1,3}[.]\d{1,3}(?![\d.]*\d)}{YOUR-MAC-TAILSCALE-IP}g;
  }
  # the Bluetooth controller built-in fallback address (the same on every watch) is not shown either
  s{(Controller fallback )\x27[0-9A-Fa-f]{12}\x27}{$1<controller default>}g;'

# clock times next to dates (when the work was done) -> the date only, in comments and documents
find "$R/app" -type f \( -name '*.js' -o -name '*.mjs' -o -name '*.py' -o -name '*.sh' -o -name '*.swift' \
  -o -name '*.java' -o -name '*.c' -o -name '*.h' -o -name '*.md' \) -print0 | xargs -0 perl -pi -e '
  if ($ARGV =~ /[.]md$/ || m{^\s*(?://|#|/?[*])} || m{\s//\s}) {
    s{((?:20\d\d-)?\d{1,2}-\d{1,2})[ T]+\d{1,2}:\d{2}(?::\d{2})?(?:\s*(?:-|\xe2\x80\x93|\xe3\x80\x9c|~|\xe2\x86\x92)\s*(?:(?:20\d\d-)?\d{1,2}-\d{1,2}\s+)?\d{1,2}:\d{2}(?::\d{2})?)?}{$1}g;
    s{(?<=[\s(])(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?(?:: | (?=[a-z])|(?=[\s),.]))}{}g;
  }
  # a log folder or file named with the date and the clock time (name_YYYYMMDD_HHMM) -> "a private log"
  s{`(?:[\w.-]+/)*(?:[A-Za-z][\w-]*_)?20\d\d[01]\d[0-3]\d[_T-][0-2]\d[0-5]\d(?:[0-5]\d)?(?![0-9A-Za-z])[\w.-]*/?`|(?:[\w.-]+/)*(?:[A-Za-z][\w-]*_)?20\d\d[01]\d[0-3]\d[_T-][0-2]\d[0-5]\d(?:[0-5]\d)?(?![0-9A-Za-z])[\w.-]*/?}{a private log}g;'
# who may allow a step on the real watch: "the owner", not a person of the work log (also across line breaks)
find "$R/app" -type f -print0 | xargs -0 perl -0777 -pi -e '
  s{\bthe user\x27s(?=\s+(?:explicit\s+)?(?:go-ahead|confirmation|approval))}{the owner\x27s}g;
  s{\bapproved(\s+)by(\s+)the(\s+)user\b}{approved$1by$2the$3owner}g;
  s{\bask(\s+)the(\s+)user\b}{ask$1the$2owner}g;
  s{\buser(\s+)go-ahead\b}{owner$1go-ahead}g;
  s{\bthe(\s+)user(\s+)has(\s+)an(\s+)iPhone\b}{the$1test$2phone$3is$4an iPhone}g;
  s{\xe3\x83\xa6\xe3\x83\xbc\xe3\x82\xb6\xe3\x83\xbc(?=\xe3\x81\xae(?:\xe6\x98\x8e\xe7\xa4\xba\xe7\x9a\x84\xe3\x81\xaa)?(?:\xe6\x89\xbf\xe8\xaa\x8d|\xe8\xa8\xb1\xe5\x8f\xaf))}{\xe6\x89\x80\xe6\x9c\x89\xe8\x80\x85}g;'
# the work log's later part is a private diary (times, devices, ids): the findings are in docs/14-17
f="$R/app/inwatch/fwpatch/RECOVERY_PLAN_ja.md"
if [ -f "$f" ]; then
  perl -0pi -e 's/\n## 26[.] .*\z/\n\n## 26 \xe4\xbb\xa5\xe9\x99\x8d\n\n* \xe5\x85\xac\xe9\x96\x8b\xe7\x89\x88\xe3\x81\xa7\xe3\x81\xaf\xe7\x9c\x81\xe3\x81\x8d\xe3\x81\xbe\xe3\x81\x97\xe3\x81\x9f\xe3\x80\x82 docs\/14_phone_route.md \xe3\x80\x9c docs\/17_watch_findings.md \xe3\x82\x92\xe8\xa6\x8b\xe3\x81\xa6\xe3\x81\x8f\xe3\x81\xa0\xe3\x81\x95\xe3\x81\x84\xe3\x80\x82\n/s' "$f"
fi

# third-party notices. Files ported from the Muse Gadgets SDK (Apache-2.0) carry its copyright line and a
# "modified" note; the full text and the list are LICENSE-APACHE-2.0 and THIRD_PARTY_NOTICES.md at the top.
# Each line: a file under app/ and how much of it comes from the SDK (port = ported as a whole, part = parts
# are ported, adapt = one function is adapted, testpart = a few Python lines follow an SDK test).The notice goes after a "#!" line; the file mode is kept.
while read -r f how; do
  p="$R/app/$f"
  [ -f "$p" ] || { echo "!! ported file not found: $f (update the list in export_research.sh)"; exit 1; }
  case "$how" in
    port) note="ported from the Muse Gadgets SDK to JavaScript for this project" ;;
    part) note="parts of this file are ported from the Muse Gadgets SDK to JavaScript for this project" ;;
    adapt) note="main() is adapted from the Muse Gadgets SDK (linux/src/musegadget/pair.py) for this project" ;;
    testpart) note="parts of this fake server (handshake, send_frame and the receive loop) follow the Muse Gadgets SDK test linux/tests/test_link_client.py" ;;
    *) echo "!! unknown notice kind for $f"; exit 1 ;;
  esac
  case "$f" in *.py|*.sh) c="#" ;; *) c="//" ;; esac
  MUSE_NOTE="$c Copyright (c) Meta Platforms, Inc. and affiliates.
$c Licensed under the Apache License, Version 2.0 (LICENSE-APACHE-2.0 at the top of the repository).
$c Modified: $note (see THIRD_PARTY_NOTICES.md).
" perl -0777 -pi -e 's{\A((?:#![^\n]*\n)?)}{$1$ENV{MUSE_NOTE}}' "$p"
  [ "$(grep -c "^$c Copyright (c) Meta Platforms" "$p")" = 1 ] || { echo "!! notice not added once: $f"; exit 1; }
done <<'NOTICES'
cloud/src/noise.js port
cloud/src/link.js port
cloud/src/muse_turn.js port
cloud/src/converse.js port
cloud/src/muse_api.js port
cloud/src/net.js port
inwatch/js/src/noise.js port
inwatch/js/src/transport.js port
inwatch/js/src/envelope.js port
inwatch/js/src/framing.js port
inwatch/js/src/proto.js port
inwatch/js/src/link.js port
inwatch/js/src/muse_turn.js port
inwatch/js/src/converse.js port
inwatch/js/src/muse_api.js port
inwatch/js/src/muse_direct.js part
inwatch/js/src/voice_call.js port
cloud/test/unit/muse_turn.test.mjs port
inwatch/js/test/unit/muse_turn.test.mjs port
gadget/mac_setup/mac_pair.py adapt
gadget/mac_setup/relay_pair.py adapt
cloud/test/fake_muse.py testpart
inwatch/js/test/e2e/fake_muse.py testpart
NOTICES
fix() {   # file under app/, perl substitution (on the whole file); stops if it changes nothing
  [ -f "$R/app/$1" ] || { echo "!! $1 not found (update export_research.sh)"; exit 1; }
  perl -0777 -pi -e "\$n += ($2); END { exit(\$n ? 0 : 3) }" "$R/app/$1" ||
    { echo "!! a rewrite for $1 did not match: the source changed, update export_research.sh"; exit 1; }
}
fix cloud/package.json 's/"license": "Apache-2[.]0"/"license": "(MIT AND Apache-2.0)"/'
fix cloud/package-lock.json 's/("": \{\s+"name": "muse-cloud-relay",\s+"version": "[^"]*",\s+"license": )"Apache-2[.]0"/$1"(MIT AND Apache-2.0)"/'
fix inwatch/native/README.md 's/\(`esp32\/tests\/vectors`, Apache-2[.]0, read at test time, not copied\)[.]/(`esp32\/tests\/vectors`, Apache-2.0): the C build reads them from the SDK at test time; the JS tests use an\nunmodified copy, `..\/js\/test\/vectors\/device_handshake_transcript_v1.json` (see THIRD_PARTY_NOTICES.md)./'
fix inwatch/fwpatch/README.md 's/No vendor bytes are stored in this folder[.]/Apart from short verification fingerprints (8-byte function prefixes and a few literal words in\n`tools\/verify_addrs.py`, and the 2-byte stock halfwords that `--feature` checks), no vendor bytes are stored in this folder./'
# the identity file of the e2e test gets an obviously fake address (whatever value the source has there,
# so a changed value cannot slip through), and the throwaway key comment says only what holds for this copy
fix cloud/test/e2e.mjs 's/(identity\.json"\), JSON\.stringify\(\{ mac: ")[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}(")/${1}02:00:00:00:00:01$2/'
fix phone/muse_phone_tail.js 's/\(its private half was deleted\)/(its private half is not in this repository and nothing depends on it)/'

# nothing personal may remain. Each finding is shown as file:line, its kind and a masked form.
mask() {   # reads "file:line:match" lines
  perl -ne 'chomp; my ($f, $l, $m) = split /:/, $_, 3; my $s = ($m =~ /^[\x20-\x7e]{2}/) ? substr($m, 0, 2) : "**";
            print "  $f:$l  [$ENV{KIND}]  $s...(" . length($m) . ")\n"'
}
found=0
scan() {   # kind, perl regex; ALLOW (env) = a regex for known harmless matches
  local out
  out=$(cd "$R" && find . -path ./.git -prune -o -type f -print0 | xargs -0 perl -ne '
    BEGIN { $re = shift @ARGV; $al = $ENV{ALLOW} || "^\$^" }
    while (/($re)/g) { my $m = $1; next if $m =~ /$al/; print "$ARGV:$.:$m\n" }
    close ARGV if eof' "$2" | KIND=$1 mask) || true
  if [ -n "$out" ]; then echo "$out"; found=1; fi
}
# kept from before: home paths, temp paths, LAN / Tailscale addresses, SDK tokens
PAT='/Us''ers/|/priv''ate/tmp|192[.]168[.]|100[.](6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])[.][0-9]+[.][0-9]+|mgst''_[A-Za-z0-9_-]{20}'
scan old-pattern "$PAT"
scan lan-ip '(?<![\d.])(?:10[.]\d{1,3}|172[.](?:1[6-9]|2\d|3[01]))[.]\d{1,3}[.]\d{1,3}(?![\d.]*\d)'
# an address written as joined strings ("A." + "B...") would hide from the address checks
scan ip-split '\d[.]["\x27`]\s*\+\s*["\x27`]\d'
scan tmp-path '/priv[a]te/var/folders|/tmp/claude-\d'
scan home-relative '(?:~|\$HOME)/(?:Documents|Desktop|Downloads)/'
# MAC / Bluetooth addresses: 4-6 groups with one separator, and 3 groups when they have a hex letter
# (3 groups of digits only are clock times).
ALLOW='^02:00:00:00:00:01$' \
scan mac '(?<![0-9A-Fa-f:-])[0-9A-Fa-f]{2}([:-])[0-9A-Fa-f]{2}(?:\g{-1}[0-9A-Fa-f]{2}){2,4}(?![0-9A-Fa-f:-])'
scan mac-partial '(?<![0-9A-Fa-f:-])(?=[0-9A-Fa-f:-]{0,7}[A-Fa-f])[0-9A-Fa-f]{2}([:-])[0-9A-Fa-f]{2}\g{-1}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:-])'
# 12 hex digits with no separator (not part of a UUID, a 0x number or a longer hex string), with a hex letter.
# Allowed: the fake BT_MAC of the adfu_ro tests and two SDK protobuf test vectors.
ALLOW='^(?:F0F1F2F3F4F5|120408042a00|0a0408042a00)$' \
scan mac-nosep '(?<![0-9A-Fa-f_./xX-])(?=[0-9A-Fa-f]{0,11}[A-Fa-f])[0-9A-Fa-f]{12}(?![0-9A-Fa-f_-])'
scan email '(?i)(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@(?:gmail|googlemail|icloud|me|mac)[.]com'
ALLOW='^gadget-(?:a1b2c3|abcdef)$' \
scan gadget-id '(?i)gadget-[0-9a-f]{4,}'
ALLOW='^usbmodem(?:1|1101|14201|FAKE[12])$' \
scan usbmodem '(?i)usbmodem[0-9a-z]+'
scan vm-id '(?i)vm[-_](?=[A-Za-z0-9]*\d)[A-Za-z0-9]{6,}'
scan token '(?i)(?:access|refresh|device|vm)_?token["\x27]?\s*[:=]\s*["\x27][A-Za-z0-9._~+/=-]{24,}'
scan host-name '(?i)(?<![A-Za-z0-9-])[A-Za-z0-9-]+[.]ts[.]net|(?<![A-Za-z0-9-])[A-Za-z0-9-]+-(?:MacBook|iMac|Mac-mini|iPhone)[A-Za-z0-9-]*'
# a date with the clock time in a name (log_YYYYMMDD_HHMM): when the work was done
scan work-time '(?<![0-9A-Za-z])20\d\d[01]\d[0-3]\d[_T-][0-2]\d[0-5]\d(?![0-9])'
# a person who allows the steps, or chose something, instead of "the owner"
scan who-allows '(?i)the user\x27s\s+(?:explicit\s+)?(?:go-ahead|confirmation|approval)|approved\s+by\s+the\s+user|ask\s+the\s+user\b|\buser\s+go-ahead|the\s+user\s+has\s+an?\s|(?:chosen|picked|selected)\s+by\s+the\s+user|\xe3\x83\xa6\xe3\x83\xbc\xe3\x82\xb6\xe3\x83\xbc\xe3\x81\xae(?:\xe6\x98\x8e\xe7\xa4\xba\xe7\x9a\x84\xe3\x81\xaa)?(?:\xe6\x89\xbf\xe8\xaa\x8d|\xe8\xa8\xb1\xe5\x8f\xaf)'
# the layout of the private notes folder in front of "a private note" / "a private log"
scan private-layout '[\w}.-]/a[ ]private[ ](?:note|log)'
# the private notes folder, its dated subfolders and the private notes must not be named any more
PNAMES=$( { printf '%s\n' "$MUSE_PN"; find "$PRIVDIR" -mindepth 1 -type d -exec basename {} \; | grep -E '20[0-9]{2}-[0-9]{2}-[0-9]{2}';
            printf '%s\n' "$MUSE_NOTES" "$MUSE_WORKDIRS"; } | grep -v '^$' | sort -u | perl -pe 'chomp; $_ = quotemeta($_) . "|"' | sed 's/|$//')
scan private-name "(?<![A-Za-z0-9_.-])(?:$PNAMES)(?![A-Za-z0-9_])"
if [ "$found" = 1 ]; then echo "!! personal data left in the export (see above)"; exit 1; fi

# this watch's own identifiers live in a private pattern file, never in this script
out=$(cd "$R" && /usr/bin/grep -rnoiE -f "$PRIV" . --exclude-dir=.git | KIND=device mask) || true
if [ -n "$out" ]; then echo "$out"; echo "!! device-specific data left in the export (see above)"; exit 1; fi
# text the private rewrite file says must never be published (only file:line and the rule's line are shown)
out=$(cd "$R" && find . -path ./.git -prune -o -type f -print0 | xargs -0 perl -e '
  my $rew = shift @ARGV; open my $h, "<", $rew or die; my @d;
  while (<$h>) { chomp; push @d, [$., qr/$1/i] if /^D (.+)$/ }
  for my $f (@ARGV) { open my $i, "<", $f or next; while (my $l = <$i>) { for (@d) { print "  $f:$.  [private text, rule file line $_->[0]]\n" if $l =~ $_->[1] } } }' "$REW") || true
if [ -n "$out" ]; then echo "$out"; echo "!! private text left in the export (see above)"; exit 1; fi
# every private value this Mac knows of, in every written form: the private pattern file (MACs also with
# "-", "_", ".", " " or no separator, as a C byte list, in reversed byte order, and their last 3 and 2 bytes),
# the SDK state in ~/.musegadget and the relay secrets (each value and 12-character pieces of long ones),
# this Mac's and its Bluetooth devices' addresses, its names and the saved Wi-Fi names. Only kinds are shown.
perl - "$R" "$PRIVDIR" "$PRIV" <<'PL' || { echo "!! private values left in the export (see above)"; exit 1; }
use strict; use warnings; use File::Find;
my ($R, $PD, $PF) = @ARGV; my $H = $ENV{HOME};
my (%mac, %lit);
sub slurp { my $f = shift; open my $h, '<', $f or return ''; local $/; my $s = <$h>; close $h; $s // '' }
sub addmac { my ($k, $v) = @_; (my $h = lc $v) =~ s/[^0-9a-f]//g; return unless length($h) == 12; return if $h =~ /^(?:00)+$|^(?:ff)+$/; $mac{$h} //= $k }
sub addlit { my ($k, $v) = @_; return unless defined $v && length($v) >= 8; $lit{lc $v} //= $k }
for my $l (split /\n/, slurp($PF)) {
  next if $l =~ /^\s*(?:#|$)/;
  (my $s = $l) =~ s/:\?//g; $s =~ s/\\//g; my @alts = ('');
  while ($s =~ /\G(?:\[([^\]]+)\]|(.))/gc) { my @c = defined $1 ? split(//, $1) : ($2); @alts = map { my $a = $_; map { $a . $_ } @c } @alts; @alts = @alts[0 .. 255] if @alts > 256 }
  for (@alts) { /^[0-9A-Fa-f]{12}$/ ? addmac('pattern file', $_) : addlit('pattern file', $_) }
}
for my $f (glob("$H/.musegadget/*.json"), glob("$PD/*.secret"), glob("$PD/*/*.secret"), glob("$PD/*/*/*.secret")) {
  my $s = slurp($f); my @v;
  if ($f =~ /[.]json$/) { while ($s =~ /"[^"]*"\s*:\s*"([^"]*)"/g) { push @v, $1 } } else { @v = ($s =~ /([A-Za-z0-9+\/=_.:-]{8,})/g) }
  for my $v (@v) {
    if ($v =~ /^[0-9A-Fa-f]{2}(?:[:-]?[0-9A-Fa-f]{2}){5}$/) { addmac('SDK state', $v); next }
    next if $v =~ m{^(?:https?|wss?)://[^/]*/?$}i || ($v =~ /^[a-z0-9-]+(?:[.][a-z0-9-]+)+$/i && $v !~ /\d{4}/) || $v =~ /^[a-z]+(?:[_ ][a-z]+)*$/i;
    addlit('SDK state or secret', $v); next if length($v) < 24;
    for (my $i = 0; $i + 12 <= length($v); $i += 2) { addlit('piece of an SDK state value or secret', substr($v, $i, 12)) }
  }
}
my $sys = `ifconfig -a 2>/dev/null` . `system_profiler SPBluetoothDataType SPAirPortDataType 2>/dev/null`;
while ($sys =~ /(?:ether|Address:|MAC Address:)\s*([0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5})/g) { addmac('this Mac or a paired device', $1) }
while ($sys =~ /inet\s+(\d+[.]\d+[.]\d+[.]\d+)/g) { addlit('address of this Mac', $1) unless $1 =~ /^127[.]/ }
for my $k (qw(ComputerName LocalHostName HostName)) { my $v = `scutil --get $k 2>/dev/null`; chomp $v; addlit('name of this Mac', $v) }
my $full = `id -F 2>/dev/null`; chomp $full; addlit('full name of the user', $full);
for my $l (split /\n/, `networksetup -listpreferredwirelessnetworks en0 2>/dev/null`) { next if $l =~ /^Preferred/; $l =~ s/^\s+|\s+$//g; addlit('Wi-Fi name', $l) }
die "!! no MAC address could be read from the private pattern file\n" unless grep { $_ eq 'pattern file' } values %mac;
my (%full, %t3, %t2);
for my $m (keys %mac) { my @b = ($m =~ /(..)/g);
  for my $o ([@b], [reverse @b]) { $full{join '', @$o} = $mac{$m}; $t3{join '', @$o[3 .. 5]} = $mac{$m}; $t2{$o->[4] . $o->[5]} = $mac{$m} } }
my @lits = sort keys %lit; my $n = 0;
my $SEP = qr/(?:[-:_. ]|,\s*(?:0x)?|\\x)/;
find({ no_chdir => 1, wanted => sub {
  my $f = $File::Find::name; return if $f =~ m{/[.]git(?:/|$)} || !-f $f;
  open my $h, '<', $f or return; my $rel = substr($f, length($R) + 1); my $ln = 0;
  while (my $l = <$h>) { $ln++; my $low = lc $l; my %why;
    (my $norm = $low) =~ s/(?<=[0-9a-f]{2})$SEP(?=[0-9a-f]{2})//g; $norm =~ s/(?<![0-9a-z])0x(?=[0-9a-f]{2})//g;
    while ($norm =~ /([0-9a-f]{6,})/g) { my $r = $1;
      $why{"MAC ($t3{$r}), last 3 bytes"} = 1 if length($r) == 6 && $t3{$r};
      if (length($r) >= 12) { for (keys %full) { $why{"MAC ($full{$_})"} = 1 if index($r, $_) >= 0 } } }
    while ($low =~ /(?<![0-9a-f])(?=([0-9a-f]{2})$SEP([0-9a-f]{2})(?![0-9a-f]))/g) { $why{"MAC ($t2{$1 . $2}), last 2 bytes"} = 1 if $t2{$1 . $2} }
    for (@lits) { $why{"$lit{$_}, length " . length($_)} = 1 if index($low, $_) >= 0 }
    for (sort keys %why) { print "  $rel:$ln  [$_]\n"; $n++ }
  }
}}, $R);
my %c; $c{$_}++ for values %mac;
print "private values checked: " . scalar(keys %mac) . " MAC addresses (" . join(', ', map { "$_ $c{$_}" } sort keys %c) . "), " . scalar(@lits) . " other values\n";
exit($n ? 1 : 0);
PL
# the research folder's .gitignore must keep build output, signatures, keys, caches and local settings out
# (android_relay/build.sh writes this Mac's address into .build/; a git add -A must not pick it up)
if [ -f "$R/.gitignore" ]; then
  miss=0
  for g in '.build/' 'build/' 'dist/' '*.idsig' '*.p12' '*.pem' '*.key' '*.pyc' '__pycache__/' '*.local.json' '.dev.vars' \
           '.env' '.env.*' '*.secret' '.musegadget/' 'APIConfig.json' 'identity.json' 'pairing.json' '*.log' '*.jsonl' '*.orig' '*.bak'; do
    grep -qxF -- "$g" "$R/.gitignore" || { echo "!! .gitignore of the research folder lacks: $g"; miss=1; }
  done
  [ "$miss" = 0 ] || { echo "!! add the rules above to $(basename "$R")/.gitignore"; exit 1; }
fi
echo "exported to $R"
