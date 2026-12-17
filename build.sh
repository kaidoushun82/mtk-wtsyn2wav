#!/bin/sh
# Build melody.elf from melody_syn.a + melody_par.a + glue.c
# usage: ./build.sh <dir containing melody_syn.a melody_par.a> [outdir]
set -e
SRC=${1:?dir with melody_syn.a/melody_par.a}
OUT=${2:-build}
mkdir -p "$OUT/syn" "$OUT/par"
(cd "$OUT/syn" && ar x "$SRC/melody_syn.a")
(cd "$OUT/par" && ar x "$SRC/melody_par.a")
clang --target=armv5te-none-eabi -mfloat-abi=soft -marm -O2 -ffreestanding -fno-builtin \
      -nostdlib -c glue.c -o "$OUT/glue.o"
ld.lld -m armelf -static -nostdlib --no-rosegment -z norelro \
       --image-base=0x10000 -e MelSyn_Init \
       -Map="$OUT/melody.map" -o "$OUT/melody.elf" \
       "$OUT"/syn/*.o "$OUT"/par/*.o "$OUT/glue.o"
echo "built $OUT/melody.elf"
