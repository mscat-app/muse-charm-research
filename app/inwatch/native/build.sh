#!/bin/zsh
# Native crypto for the DT Ultra 4 Pro firmware blob: host tests + Cortex-M33 build + size + emulated bench.
# Writes only into ./build. Never touches hardware or firmware images.
#
#   ./build.sh            host KATs, Noise vector replay, node:crypto differential, M33 build, bench
#   ./build.sh --million  additionally runs the RFC 7748 1,000,000-iteration X25519 test (~3 min)
#
# Python environments (override with env vars):
#   GADGET_PY  python with the Muse SDK deps (pyca/cryptography), for the SDK cross-check
#   LINK_PY    python with pyelftools (minilink)        default ../.venv/bin/python (../tools/setup_venv.sh)
#   EMU_PY     python with unicorn + capstone (M33 bench) default ../.venv/bin/python
set -e
H=${0:A:h}; cd $H
GADGET_PY=${GADGET_PY:-${H:h:h:h}/venv-gadget/bin/python}
SDK_SRC=${SDK_SRC:-${H:h:h:h}/third_party/muse-gadget-sdk/linux/src}
VECTORS=${VECTORS:-${H:h:h:h}/third_party/muse-gadget-sdk/esp32/tests/vectors/device_handshake_transcript_v1.json}
VENV_PY=${H:h}/.venv/bin/python   # inwatch/.venv, made by ../tools/setup_venv.sh
LINK_PY=${LINK_PY:-$VENV_PY}
EMU_PY=${EMU_PY:-$VENV_PY}
for p in $LINK_PY $EMU_PY; do
  [[ -x $p ]] || { echo "missing Python environment $p: run ../tools/setup_venv.sh"; exit 2; }
done
# decompressed vendor app.bin (read only), unpacked by ../fwpatch/build.sh step 1; optional
APP_BIN=${APP_BIN:-${H:h:h:h}/firmware/patched/work/stock/app.bin}
GXWS_C=${GXWS_C:-${H:h}/fwpatch/src/gxws.c}
mkdir -p build/host build/m33

echo "== host: known-answer tests (ASan+UBSan)"
clang -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-sanitize-recover=all \
  -o build/host/test_vectors test/test_vectors.c src/x25519.c src/aesgcm.c
./build/host/test_vectors | tail -1
if [[ "$1" == "--million" ]]; then
  clang -O2 -o build/host/test_vectors_fast test/test_vectors.c src/x25519.c src/aesgcm.c
  ./build/host/test_vectors_fast --million | grep -E 'iter 1000000|passed'
fi

echo "== host: binding glue with a mock firmware (ASan+UBSan)"
clang -O1 -g -Wall -Wextra -fsanitize=address,undefined -fno-sanitize-recover=all -DNC_FW_MOCK \
  -o build/host/test_bind test/test_bind.c
./build/host/test_bind | tail -1

echo "== host: Muse SDK Noise_XX vectors replayed with the native X25519 / AES-GCM"
clang -O2 -shared -fPIC -o build/host/libnc.dylib src/x25519.c src/aesgcm.c
PYTHONPATH=$SDK_SRC $GADGET_PY test/noise_replay.py build/host/libnc.dylib $VECTORS | tail -1

echo "== host: differential test vs node:crypto"
clang -O2 -fsanitize=address,undefined -o build/host/nc_cli test/nc_cli.c src/x25519.c src/aesgcm.c
node test/diff_node.mjs build/host/nc_cli ${DIFF_CASES:-3000}

echo "== Cortex-M33 build (same flags as bindings/build.sh)"
CF=(-target thumbv8m.main-none-eabihf -mcpu=cortex-m33 -mfloat-abi=hard -Os -ffreestanding -fno-builtin -nostdlib
    -fno-exceptions -fno-unwind-tables -fno-asynchronous-unwind-tables -ffunction-sections -fdata-sections
    -fno-jump-tables -fno-common -fno-stack-protector -Wall -Wextra)
clang $CF -DNC_STANDALONE_ENTRY -c crypto_bind.c -o build/m33/crypto_bind.o
# the object must be self-contained: no undefined symbols (no memcpy/memset/__aeabi_* calls)
if nm build/m33/crypto_bind.o | grep -q ' U '; then nm build/m33/crypto_bind.o | grep ' U '; echo "undefined symbols"; exit 1; fi
# illustrative base; fw-tool chooses the real one
$LINK_PY -I tools/minilink.py build/m33/crypto_bind.o ${CRYPTO_BASE:-0x102e0000} build/m33/crypto_bind.bin > build/m33/crypto_bind.map.json
echo "crypto_bind.bin: $(stat -f %z build/m33/crypto_bind.bin) bytes (X25519 + AES-256-GCM + TRNG + JS glue)"
clang $CF -c src/x25519.c -o build/m33/x25519.o
clang $CF -c src/aesgcm.c -o build/m33/aesgcm.o
size -m build/m33/x25519.o build/m33/aesgcm.o build/m33/crypto_bind.o 2>/dev/null | grep -E 'Section __text|^Segment|\.o' || true
$LINK_PY -I - build/m33/x25519.o build/m33/aesgcm.o build/m33/crypto_bind.o <<'EOF'
import sys
from elftools.elf.elffile import ELFFile
for f in sys.argv[1:]:
    e = ELFFile(open(f, 'rb'))
    t = sum(s['sh_size'] for s in e.iter_sections() if s.name.startswith('.text'))
    r = sum(s['sh_size'] for s in e.iter_sections() if s.name.startswith('.rodata'))
    print(f'  {f.split("/")[-1]:16s} text {t:5d} B  rodata {r:4d} B')
EOF

echo "== linked blob executed on unicorn Cortex-M33 with the firmware JS API / TRNG HAL emulated"
$EMU_PY -I tools/emu_bind.py build/m33/crypto_bind.bin build/m33/crypto_bind.map.json | tail -1

if [[ -f $GXWS_C ]]; then
  echo "== unity build check: gxws.c + crypto_bind.c in one translation unit"
  printf '#include "%s"\n#include "%s"\n' $GXWS_C $H/crypto_bind.c > build/m33/unity_check.c
  clang $CF -c build/m33/unity_check.c -o build/m33/unity_check.o && echo "unity build OK"
fi

if [[ -f $APP_BIN ]]; then
  echo "== TRNG HAL identification re-checked on $APP_BIN"
  $LINK_PY -I tools/trng_evidence.py $APP_BIN | tail -1
fi

echo "== Cortex-M33 emulated run + instruction count (unicorn)"
clang $CF -c test/bench_main.c -o build/m33/bench.o
$LINK_PY -I tools/minilink.py build/m33/bench.o 0x10000000 build/m33/bench.bin > build/m33/bench.map.json
$EMU_PY -I tools/bench_m33.py build/m33/bench.bin build/m33/bench.map.json build/host/libnc.dylib
echo "== all done"
