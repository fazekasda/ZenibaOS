#!/usr/bin/env bash
# K16: the stuck app tests.
#
# usage: run.sh <repository root> <pinned MicroPython source tree> <work directory>
#
# Runs the timing rules and the reboot record (host_stuck.c) and, on the pinned
# unix port with k16-vm-abort-gate.patch, a real VM abort. Then plants defects,
# and each must fail the case named for it.
set -euo pipefail

root=$1
mpy=$2
work=$3
here=$(cd "$(dirname "$0")" && pwd)
stuck=$root/experiment/netnative/stuck
fake=$root/experiment/netnative/test/native/shutdown_cover/fakehw
jobs=${JOBS:-4}
mkdir -p "$work/src"
status=0

host() { # source directory, log
  cc -std=c11 -Wall -Wextra -Werror -fsanitize=address,undefined -fno-sanitize-recover=all \
    -I "$1" -I "$fake" "$here/host_stuck.c" "$1/zeniba_stuck.c" -o "$work/host" || return 2
  "$work/host" > "$2" 2>&1
}

rc=0
host "$stuck" "$work/host-log" || rc=$?
cat "$work/host-log"
[ "$rc" -eq 0 ] || { echo "FAIL host test (exit $rc)"; exit 1; }

# <case that must fail>@<file>@<sed expression>
mutants=(
  "responsive_long_press@zeniba_stuck.c@s/if (seq != h->seq) {/if (h->seq == 0) {/"
  "release@zeniba_stuck.c@s/if (!home) {/if (!home \&\& h->seq == 0) {/"
  "stuck_and_caught@zeniba_stuck.c@s/h->stage == 1 \&\& held >= ZHS_ABORT_US/h->stage == 9/"
  "native_reboot@zeniba_stuck.c@s/seq == h->seq \&\& h->stage == 3/h->stage == 3/"
  "timer_wrap@zeniba_stuck.c@s/if (h->stage == 0 \&\& held >= ZHS_INTERRUPT_US) {/if (h->stage == 0 \&\& now_us >= h->since + ZHS_INTERRUPT_US) {/"
  "worker@zeniba_stuck.c@s/w->offered = true;/w->offered = false;/"
  "worker@zeniba_stuck.c@s/w->tries == 0 ? ZHS_GRACE_US : ZHS_RETRY_US/ZHS_RETRY_US/"
  "native_reboot@zeniba_stuck.c@s/++h->released < 2/++h->released < 1/"
  "spans@zeniba_stuck.c@s/if (s->depth++ == 0) {/s->depth++; {/"
  "spans@zeniba_stuck.c@s/s->count = s->count == UINT32_MAX ? 1 : s->count + 1;/s->count = 1;/"
  "record@zeniba_stuck_rp2.c@s/0x4b160001u/0x7d280001u/"
)
for m in "${!mutants[@]}"; do
  IFS=@ read -r expect file edit <<<"${mutants[m]}"
  cp -f "$stuck"/*.[ch] "$work/src/"
  chmod u+w "$work/src"/*
  sed -i "$edit" "$work/src/$file"
  if cmp -s "$stuck/$file" "$work/src/$file"; then
    echo "FAIL mutant $((m + 1)) did not apply"; status=1; continue
  fi
  rc=0
  host "$work/src" "$work/mutant.log" || rc=$?
  if [ "$rc" -ne 0 ] && grep -q "^FAIL $expect:" "$work/mutant.log"; then
    echo "ok   mutant $((m + 1)) caught by: $expect"
  else
    cat "$work/mutant.log"; echo "FAIL mutant $((m + 1)) (exit $rc)"; status=1
  fi
done

# The real abort.
cp -R --no-preserve=mode "$mpy" "$work/mp"
variant=zeniba-netnative
mkdir -p "$work/mp/ports/unix/variants/$variant"
cp -R "$here/../unix-variant/." "$work/mp/ports/unix/variants/$variant/"
patch -s -p1 --fuzz=0 --no-backup-if-mismatch -d "$work/mp" < "$root/experiment/netnative/patches/k16-vm-abort-gate.patch"
build() {
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant USER_C_MODULES="$here/usermod" MICROPY_PY_THREAD=1 \
    CFLAGS_EXTRA=-DMICROPY_ENABLE_VM_ABORT=1 >> "$work/build-log" 2>&1 || { tail -n 30 "$work/build-log"; return 1; }
}
exe=$work/mp/ports/unix/build-$variant/micropython
run_vm() {
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 120 "$exe" "$here/test_vm_abort.py" > "$1" 2>&1
}
build
rc=0
run_vm "$work/vm-log" || rc=$?
cat "$work/vm-log"
[ "$rc" -eq 0 ] || { echo "FAIL vm abort run (exit $rc)"; exit 1; }

cp "$work/mp/py/scheduler.c" "$work/scheduler.c"
sed -i 's/^        zeniba_sched_end();$//' "$work/mp/py/scheduler.c"
! grep -q '^        zeniba_sched_end();$' "$work/mp/py/scheduler.c"
build
rc=0
run_vm "$work/span-mutant.log" || rc=$?
if [ "$rc" -ne 0 ] && grep -q '^FAIL scheduled_span_balanced$' "$work/span-mutant.log"; then
  echo "ok   mutant $((${#mutants[@]} + 1)) caught by: scheduled_span_balanced"
else
  cat "$work/span-mutant.log"; echo "FAIL span mutant (exit $rc)"; status=1
fi
cp "$work/scheduler.c" "$work/mp/py/scheduler.c"
sed -i 's/ \&\& MP_STATE_VM(sched_state) >= 0) {$/) {/' "$work/mp/py/scheduler.c"
! grep -q 'sched_state) >= 0) {$' "$work/mp/py/scheduler.c"
build
rc=0
run_vm "$work/vm-mutant.log" || rc=$?
if [ "$rc" -ne 0 ] && grep -q '^FAIL abort_deferred_while_locked$' "$work/vm-mutant.log"; then
  echo "ok   mutant $((${#mutants[@]} + 2)) caught by: abort_deferred_while_locked"
else
  cat "$work/vm-mutant.log"; echo "FAIL gate mutant (exit $rc)"; status=1
fi

if [ "$status" -eq 0 ]; then
  echo "stuck app tests: ok"
fi
exit "$status"
