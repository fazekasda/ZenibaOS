#!/bin/sh
# Runs what tests/build.sh built:
#   tests/run.sh [--jobs N] <output dir> <zeniba_layout.ld>
# Prints the logs; exits non-zero if a test fails or a mutant passes. The
# tests run one after another, so nothing here competes with host_flash while
# it measures real time. Then at most N mutants run at once.
set -u
. "$(dirname "$0")/jobs.sh"
jobs=1
if [ "${1:-}" = --jobs ]; then
    jobs=$2
    shift 2
fi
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
mutants=
for m in "$out"/mutant-*; do
    case "$m" in *.c|*.d|*.log|*.status) continue ;; esac
    mutants="$mutants ${m##*/}"
done
rm -f "$out"/mutant-*.status
run_mutants "$out" $mutants
for name in $mutants; do
    m=$out/$name
    name=${name#mutant-}
    if ! mutant_failed "$m"; then
        echo "FAIL mutant $name failed no check of the host tests (status $(cat "$m.status"))"
        status=1
    else
        line=$(grep -m1 -E "^FAIL .*: psram [0-9]+ stack" "$m.log" || grep -m1 "^FAIL" "$m.log")
        echo "ok   mutant $name fails: $line"
    fi
done
[ "$status" -eq 0 ] && echo "storage host tests: ok"
exit "$status"
