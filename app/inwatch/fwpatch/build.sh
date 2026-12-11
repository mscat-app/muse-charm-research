#!/bin/zsh
# fwpatch: build the patched OTA (gxws WebSocket binding + native X25519/AES-GCM/TRNG on system.test)
# for the DT Ultra 4 Pro, fw 1.77.1 C191 D2, and verify it. BUILD ONLY: nothing here talks to a watch,
# a serial port, a USB disk or a flashing tool.
#
#   ./build.sh                 full pipeline (about 1.5 minutes), incl. the TEMP-only delivery packages (steps 10-13)
#
# Inputs (env overrides):
#   STOCK    stock OTA (read only)            default ../../../firmware/ota_C191_D2_V1_77_1.bin
#   OUTDIR   where vendor-derived output goes default ../../../firmware/patched   (never inside muse-app)
#   NATIVE   native crypto sources            default ../native
#   LINK_PY  python with pyelftools + capstone   default ../.venv/bin/python (../tools/setup_venv.sh)
#   EMU_PY   python with unicorn >= 2.1          default ../.venv/bin/python
#   BACKUP_GUI  optional backup of the watch's /gui folder, scanned for @system.test users
set -e
setopt pipefail   # a failing step stops the build even when its output is piped (tee, tail)
H=${0:A:h}; cd $H
ROOT=${H:h:h:h}
STOCK=${STOCK:-$ROOT/firmware/ota_C191_D2_V1_77_1.bin}
OUTDIR=${OUTDIR:-$ROOT/firmware/patched}
OUT=$OUTDIR/ota_C191_D2_V1_77_1_gxws_crypto.bin
ROLLBACK=$OUTDIR/ota_C191_D2_V1_77_1_stock_rollback_4part.bin
WORK=$OUTDIR/work
NATIVE=${NATIVE:-$H/../native}
VENV_PY=${H:h}/.venv/bin/python   # inwatch/.venv, made by ../tools/setup_venv.sh (pyelftools, capstone, unicorn)
LINK_PY=${LINK_PY:-$VENV_PY}
EMU_PY=${EMU_PY:-$VENV_PY}
for p in $LINK_PY $EMU_PY; do
  [[ -x $p ]] || { echo "missing Python environment $p: run ../tools/setup_venv.sh (see ../tools/requirements.txt)"; exit 2; }
done
BACKUP_GUI=${BACKUP_GUI:-$ROOT/backup/system_2026-12-11/gui}
BLOB_VA=0x102dee80   # = 0x10000000 + stock app.bin length (0x2dee80)
mkdir -p build $OUTDIR

echo "== 1. unpack the stock OTA, check every layer and that each repack step is byte-exact"
python3 -I tools/fwpatch.py extract --stock $STOCK --work $WORK

echo "== 2. every firmware address the blob uses, re-checked on the stock app.bin"
$LINK_PY -I tools/verify_addrs.py $WORK/stock/app.bin | tail -1
$LINK_PY -I $NATIVE/tools/trng_evidence.py $WORK/stock/app.bin | tail -1

echo "== 3. compile + link the blob (src/gxws.c + native/crypto_bind.c, one translation unit)"
CF=(-target thumbv8m.main-none-eabihf -mcpu=cortex-m33 -mfloat-abi=hard -Os -ffreestanding -fno-builtin -nostdlib
    -fno-exceptions -fno-unwind-tables -fno-asynchronous-unwind-tables -ffunction-sections -fdata-sections
    -fno-jump-tables -fno-common -fno-stack-protector -Wall -Wextra -Wno-unused-parameter)
for n in 1 2; do
  clang $CF -DGXWS_WITH_CRYPTO -I $NATIVE -c src/gxws.c -o build/blob$n.o
  $LINK_PY -I tools/minilink.py build/blob$n.o $BLOB_VA build/blob$n.bin > build/blob$n.map.json
done
cmp -s build/blob1.bin build/blob2.bin && echo "reproducible: two builds byte-identical" || { echo "blob build not reproducible"; exit 1; }
mv build/blob1.o build/blob.o; mv build/blob1.bin build/blob.bin; mv build/blob1.map.json build/blob.map.json
rm -f build/blob2.*
if nm build/blob.o | grep -q ' U '; then nm build/blob.o | grep ' U '; echo "undefined symbols"; exit 1; fi
echo "blob: $(stat -f %z build/blob.bin) bytes at $BLOB_VA, sha256 $(shasum -a 256 build/blob.bin | cut -c1-16)..., no undefined symbols"

echo "== 4. patch app.bin, rebuild inner AOTA -> TEMP.bin -> outer OTA"
python3 -I tools/fwpatch.py build --stock $STOCK --blob build/blob.bin --map build/blob.map.json --out $OUT --work $WORK \
  | python3 -c 'import json,sys; r=json.load(sys.stdin); print("out", r["out"], r["out_size"], "bytes, sha256", r["out_sha256"]); print("app", r["app"]); print("temp", r["temp"]); print("omitted", r["omitted"])'

echo "== 5. independent validator (shares no code with the builder)"
$LINK_PY -I tools/validate_ota.py --stock $STOCK --patched $OUT --dump-app $WORK/patched/app_from_ota.bin | tee $OUT.validate.txt

echo "== 6. the appended code taken from the final OTA, executed on unicorn Cortex-M33"
$EMU_PY -I tools/emu_blob.py $WORK/patched/app_from_ota.bin | tee $OUT.emu.txt | tail -1

echo "== 7. validator negative tests (it must reject 8 broken variants and accept the stock partition set)"
$LINK_PY -I tools/test_validator.py --stock $STOCK --patched $OUT --work $WORK --python $LINK_PY | tail -1

echo "== 8. rollback package: stock content, same 4-partition set (no mbrec/param), validated"
python3 -I tools/fwpatch.py rollback --stock $STOCK --out $ROLLBACK \
  | python3 -c 'import json,sys; r=json.load(sys.stdin); print("rollback", r["out"], r["out_size"], "bytes, sha256", r["out_sha256"]); print("partitions", r["partitions"])'
$LINK_PY -I tools/validate_ota.py --stock $STOCK --patched $ROLLBACK --rollback | tee $ROLLBACK.validate.txt | tail -1
if $LINK_PY -I tools/validate_ota.py --stock $STOCK --patched $OUT --rollback > /dev/null; then
  echo "rollback validator accepted the PATCHED image"; exit 1
else echo "rollback validator rejects the patched image (as it must)"; fi

echo "== 9. who imports @system.test (firmware layers + installed apps backup)"
EXTRA=(); [[ -d $BACKUP_GUI ]] && EXTRA=(--extra $BACKUP_GUI)
python3 -I tools/scan_system_test.py --work $WORK $EXTRA | tail -1

# ---- TEMP-only delivery packages (recovery plan 1.2): only fw0_temp (file_id 254) is written by the app,
# so no live resource partition, bootloader or partition table is touched while the package is applied.
ROLLBACK_T=$OUTDIR/ota_C191_D2_V1_77_1_stock_rollback_temp1.bin
OUT_T=$OUTDIR/ota_C191_D2_V1_77_1_gxws_crypto_temp1.bin
REPRO=$WORK/repro_temp1.bin
summ() { python3 -c 'import json,sys; r=json.load(sys.stdin); print(r["label"]+":", r["out"], r["out_size"], "bytes, sha256", r["out_sha256"]); print("  partitions", [p["file_name"]+"/"+str(p["file_id"]) for p in r["partitions"]], "TEMP identical to stock:", r["temp"]["identical_to_stock_temp"], "app identical to stock:", r["app"]["identical_to_stock"])'; }
echo "== 10. TEMP-only packages: stock rollback (stock TEMP.bin) + patched (TEMP.bin taken unchanged from step 4), each built twice"
python3 -I tools/temp_only.py --stock $STOCK --source-ota $STOCK --out $ROLLBACK_T --label "rollback TEMP-only" | summ
python3 -I tools/temp_only.py --stock $STOCK --source-ota $STOCK --out $REPRO > /dev/null
cmp -s $ROLLBACK_T $REPRO && echo "reproducible: rollback TEMP-only built twice, byte-identical" || { echo "rollback TEMP-only not reproducible"; exit 1; }
python3 -I tools/temp_only.py --stock $STOCK --source-ota $OUT --expect-app $WORK/patched/app.bin --out $OUT_T --label "patched TEMP-only" | summ
python3 -I tools/temp_only.py --stock $STOCK --source-ota $OUT --expect-app $WORK/patched/app.bin --out $REPRO > /dev/null
cmp -s $OUT_T $REPRO && echo "reproducible: patched TEMP-only built twice, byte-identical" || { echo "patched TEMP-only not reproducible"; exit 1; }
rm -f $REPRO $REPRO.build.json

echo "== 11. independent validator, TEMP-only mode (file_id whitelist {254})"
$LINK_PY -I tools/validate_ota.py --stock $STOCK --patched $ROLLBACK_T --temp-only --expect stock | tee $ROLLBACK_T.validate.txt | tail -2
$LINK_PY -I tools/validate_ota.py --stock $STOCK --patched $OUT_T --temp-only --expect patched --blob build/blob.bin | tee $OUT_T.validate.txt | tail -2
if $LINK_PY -I tools/validate_ota.py --stock $STOCK --patched $OUT_T --temp-only --expect stock > /dev/null; then
  echo "TEMP-only rollback mode accepted the PATCHED package"; exit 1
else echo "TEMP-only rollback mode rejects the patched package (as it must)"; fi
if $LINK_PY -I tools/validate_ota.py --stock $STOCK --patched $OUT --temp-only --expect patched > /dev/null; then
  echo "TEMP-only mode accepted the 4-partition package"; exit 1
else echo "TEMP-only mode rejects the 4-partition package (as it must)"; fi

echo "== 12. TEMP-only negative tests (file_id 1/2/3, extra entries, bad CRCs, data_size 0, wrong board, ...)"
$LINK_PY -I tools/test_validator.py --stock $STOCK --work $WORK --python $LINK_PY --temp-only-rollback $ROLLBACK_T \
  --temp-only-patched $OUT_T --patched $OUT --blob build/blob.bin | tail -1

echo "== 13. the 4-partition outputs are unchanged"
# rollback_4part is stock content and must never change; the patched one changes only if the blob sources do
RB4=$(shasum -a 256 $ROLLBACK | cut -c1-64); PT4=$(shasum -a 256 $OUT | cut -c1-64)
[[ $RB4 == a2e9398a* ]] && echo "rollback_4part sha256 $RB4 (unchanged)" || { echo "rollback_4part sha256 changed: $RB4"; exit 1; }
[[ $PT4 == f7cc82bc* ]] && echo "gxws_crypto sha256 $PT4 (unchanged)" || echo "NOTE: gxws_crypto sha256 is now $PT4 (expected only after a source change)"
echo "== all done: $OUT"
echo "   TEMP-only (delivery path): $OUT_T"
echo "   TEMP-only rollback:        $ROLLBACK_T"
