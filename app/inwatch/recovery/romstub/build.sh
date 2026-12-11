#!/bin/zsh
# romstub: build the ROM-only eMMC read stub (source only in git; output in ./build).
# BUILD ONLY: nothing here talks to a watch, a serial port, a USB device or a flashing tool.
#
#   ./build.sh            compile twice (reproducibility check), link at RS_CODE_BASE, size check
#
# Env overrides:
#   LINK_PY   python with pyelftools (+capstone for the listing)   default ../../.venv/bin/python
#   OUT       output directory                                     default ./build
set -e
setopt pipefail
H=${0:A:h}; cd $H
INWATCH=${H:h:h}
LINK_PY=${LINK_PY:-$INWATCH/.venv/bin/python}
MINILINK=$INWATCH/fwpatch/tools/minilink.py
OUT=${OUT:-$H/build}
[[ -x $LINK_PY ]] || { echo "missing Python environment $LINK_PY (see ../../tools/setup_venv.sh)"; exit 2; }
[[ -f $MINILINK ]] || { echo "missing $MINILINK"; exit 2; }
command -v clang > /dev/null || { echo "clang not found"; exit 2; }
mkdir -p $OUT

BASE=$(sed -n 's/^#define RS_CODE_BASE *\(0x[0-9a-fA-F]*\)u.*/\1/p' romstub.h)
CODE_MAX=$(sed -n 's/^#define RS_CODE_MAX *\(0x[0-9a-fA-F]*\)u.*/\1/p' romstub.h)
[[ -n $BASE && -n $CODE_MAX ]] || { echo "cannot read RS_CODE_BASE / RS_CODE_MAX from romstub.h"; exit 1; }

# Same code-generation flags as fwpatch/build.sh step 3.
CF=(-target thumbv8m.main-none-eabihf -mcpu=cortex-m33 -mfloat-abi=hard -Os -ffreestanding -fno-builtin -nostdlib
    -fno-exceptions -fno-unwind-tables -fno-asynchronous-unwind-tables -ffunction-sections -fdata-sections
    -fno-jump-tables -fno-common -fno-stack-protector -Wall -Wextra -Werror -Wno-unused-parameter)

for n in 1 2; do
  clang $CF -c romstub.c -o $OUT/romstub$n.o
  $LINK_PY -I $MINILINK $OUT/romstub$n.o $BASE $OUT/romstub$n.bin > $OUT/romstub$n.map.json
done
cmp -s $OUT/romstub1.bin $OUT/romstub2.bin || { echo "stub build not reproducible"; exit 1; }
mv $OUT/romstub1.o $OUT/romstub.o; mv $OUT/romstub1.bin $OUT/romstub.bin; mv $OUT/romstub1.map.json $OUT/romstub.map.json
rm -f $OUT/romstub2.*

if nm $OUT/romstub.o | grep -q ' U '; then nm $OUT/romstub.o | grep ' U '; echo "undefined symbols (libc call emitted?)"; exit 1; fi
SIZE=$(stat -f %z $OUT/romstub.bin)
(( SIZE <= CODE_MAX )) || { echo "stub is $SIZE bytes, limit $CODE_MAX"; exit 1; }
ENTRY=$($LINK_PY -c 'import json,sys; print(json.load(open(sys.argv[1]))["romstub_entry"])' $OUT/romstub.map.json)
[[ $ENTRY == $(printf '0x%x' $(( BASE | 1 ))) ]] || { echo "romstub_entry at $ENTRY, expected base|1"; exit 1; }

$LINK_PY -I - $OUT/romstub.bin $BASE > $OUT/romstub.lst <<'EOF'
import sys, capstone
d = open(sys.argv[1], 'rb').read(); base = int(sys.argv[2], 16)
md = capstone.Cs(capstone.CS_ARCH_ARM, capstone.CS_MODE_THUMB | capstone.CS_MODE_MCLASS)
for i in md.disasm(d, base):
    print('%08x: %-10s %-8s %s' % (i.address, i.bytes.hex(), i.mnemonic, i.op_str))
EOF
echo "romstub: $SIZE bytes at $BASE (limit $CODE_MAX), entry $ENTRY, sha256 $(shasum -a 256 $OUT/romstub.bin | cut -c1-16)..., reproducible, no undefined symbols"
