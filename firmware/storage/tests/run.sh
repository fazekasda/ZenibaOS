#!/bin/sh
# Runs what tests/build.sh built:  tests/run.sh <output dir> <zeniba_layout.ld>
# Prints the logs; exits non-zero if a test fails or a mutant passes.
set -u
out=$1
ld=$2
status=0
"$out/host_layout" "$ld" || status=1
"$out/host_flash" || status=1
if [ -x "$out/host_dma_regs" ]; then
    "$out/host_dma_regs" || status=1
fi
if [ -x "$out/host_msc" ]; then
    "$out/host_msc" || status=1
fi
for m in "$out"/mutant-*; do
    case "$m" in *.c|*.d|*.log) continue ;; esac
    name=${m##*/mutant-}
    if "$m" > "$m.log" 2>&1; then
        echo "FAIL mutant $name passed the host tests"
        status=1
    else
        line=$(grep -m1 -E "^FAIL .*: psram [0-9]+ stack" "$m.log" || grep -m1 "^FAIL" "$m.log")
        echo "ok   mutant $name fails: $line"
    fi
done
[ "$status" -eq 0 ] && echo "storage host tests: ok"
exit "$status"
