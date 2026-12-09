#!/bin/sh
# Runs what tests/build.sh built:  tests/run.sh <output dir>
# Exits non-zero if host_disk fails or a mutant passes.
set -u
out=$1
status=0
"$out/host_disk" || status=1
for m in "$out"/mutant-*; do
    case "$m" in *.d|*.log) continue ;; esac
    name=${m##*/mutant-}
    if "$m" > "$m.log" 2>&1; then
        echo "FAIL mutant $name passed host_disk"
        status=1
    else
        echo "ok   mutant $name fails: $(grep -m1 '^FAIL' "$m.log")"
    fi
done
[ "$status" -eq 0 ] && echo "usbdisk host tests: ok"
exit "$status"
