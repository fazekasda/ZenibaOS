#!/bin/sh
# Runs what tests/build.sh built:  tests/run.sh [--jobs N] <output dir>
# Exits non-zero if host_disk fails or a mutant passes. host_disk runs alone,
# then at most N mutants at once.
set -u
. "$(dirname "$0")/../../storage/tests/jobs.sh"
jobs=1
if [ "${1:-}" = --jobs ]; then
    jobs=$2
    shift 2
fi
out=$1
status=0
"$out/host_disk" || status=1
mutants=
for m in "$out"/mutant-*; do
    case "$m" in *.d|*.log|*.status) continue ;; esac
    mutants="$mutants ${m##*/}"
done
rm -f "$out"/mutant-*.status
run_mutants "$out" $mutants
for name in $mutants; do
    m=$out/$name
    name=${name#mutant-}
    if ! mutant_failed "$m"; then
        echo "FAIL mutant $name failed no check of host_disk (status $(cat "$m.status"))"
        status=1
    else
        echo "ok   mutant $name fails: $(grep -m1 '^FAIL' "$m.log")"
    fi
done
[ "$status" -eq 0 ] && echo "usbdisk host tests: ok"
exit "$status"
