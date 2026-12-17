#!/usr/bin/env bash
# N13: check the runtime patch and run the stop and soft reset host tests.
#
# usage: run.sh <firmware/runtime> <firmware/net> <patch> <work directory>
#
# First applies the patch to a copy of zeniba_runtime.c and checks that each
# new call follows the existing call it pairs with, in the function the
# tests model. Then builds test_net_life.c with zeniba_net_life.c,
# zeniba_net_ops.c and zeniba_ops.c three times: with AddressSanitizer and
# UndefinedBehaviorSanitizer, with ThreadSanitizer, and optimised without
# sanitizers. Then plants each mutant below into a copy of zeniba_net_life.c
# and requires the named case to fail it. Writes only below the work
# directory.
set -euo pipefail

rt=$1
net=$2
patchfile=$3
work=$4
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}
status=0

mkdir -p "$work/patched"
cp "$rt/zeniba_runtime.c" "$work/patched/"
if (cd "$work/patched" && patch -s -p3 --no-backup-if-mismatch < "$patchfile"); then
  echo "ok   patch applies to zeniba_runtime.c"
else
  echo "FAIL patch does not apply to zeniba_runtime.c"; exit 1
fi

# order <function> <first> <second>: inside the function's body, the first
# line matching <first> comes before a line matching <second>.
order() {
  if awk -v fn="$1" -v a="$2" -v b="$3" '
    index($0, fn) == 1 && /\{$/ { inside = 1; next }
    inside && /^}/ { inside = 0 }
    inside && index($0, a) && !seen_a { seen_a = NR }
    inside && index($0, b) && seen_a && NR > seen_a { ok = 1 }
    END { exit ok ? 0 : 1 }' "$work/patched/zeniba_runtime.c"; then
    echo "ok   $1: $2 then $3"
  else
    echo "FAIL $1: $2 then $3"; status=1
  fi
}
order "static void teardown(" "zo_stop_slot(slot)" "znl_stop_slot(slot)"
order "void zeniba_soft_reset_begin(" "zo_shutdown();" "znl_reset();"
order "static void vm_roots_clear(" "zo_shutdown();" "znl_reset();"
order "static mp_obj_t zeniba_init(" "zo_reset();" "znl_reset();"
order "static void dispatch(" "znl_held(cmd->slot)" "znl_begin(cmd->slot, cmd->generation)"
order "static void dispatch(" "teardown(cmd->slot, s);" "znl_begin(cmd->slot, cmd->generation)"
# The sweep follows mp_thread_deinit(), whose wrapper ends in vm_roots_clear().
order "void __wrap_mp_thread_deinit(" "__real_mp_thread_deinit();" "vm_roots_clear();"
grep -q '^#include "zeniba_net_life.h"$' "$work/patched/zeniba_runtime.c" \
  || { echo "FAIL patch does not include zeniba_net_life.h"; status=1; }

# Each mutant: the case that must catch it, then a sed expression on
# zeniba_net_life.c.
mutants=(
  "a stop cancels every resource of the slot|s/            ids\[n++\] = r->identity;/            (void)0;/"
  "a stop cancels every resource of the slot|s/        if (r->state == RES_OPEN \&\& r->identity.slot == slot) {/        if (r->state == RES_OPEN) {/"
  "a stop cancels every resource of the slot|/^uint32_t znl_stop_slot/,/^}/s/        zno_untrack(\&ids\[i\]);/        ;/"
  "a closing index waits for core 0|/^uint32_t znl_stop_slot/,/^}/s/            r->state = RES_CLOSING;/            r->state = RES_EMPTY;/"
  "a stopped peer and a reset with no poll leave nothing before the sweep|s/            h.reap(h.ctx, \&ids\[i\]);/            ;/"
  "a stopped peer and a reset with no poll leave nothing before the sweep|s/^    zno_reset();/    ;/"
  "a stopped peer and a reset with no poll leave nothing before the sweep|s/        if (table\[i\].state != RES_EMPTY) {/        if (table[i].state == RES_OPEN) {/"
  "late calls of a stopped instance or an old VM change nothing|s/^    epoch++;/    ;/"
  "late calls of a stopped instance or an old VM change nothing|s/ || live_generation\[id->slot\] != id->generation//"
  "late calls of a stopped instance or an old VM change nothing|s/^    live_generation\[slot\] = 0;/    ;/"
  "late calls of a stopped instance or an old VM change nothing|s/    if (r->state == RES_CLOSING \&\& same_identity(\&r->identity, id)) {/    if (r->state == RES_CLOSING) {/"
  "a close drops pending readiness and waits for core 0|/^zn_status_t znl_close/,/^}/s/    zno_untrack(id);/    ;/"
  "a stop during an open cancels it|s/    if (t == ZN_STATUS_OK \&\& !still) {/    if (0) {/"
)

common=(-std=gnu11 -Wall -Wextra -Werror -pthread)

build() { # name, net life source directory, extra flags...
  local name=$1 dir=$2; shift 2
  "$cc" "${common[@]}" -I "$dir" -I "$rt" -I "$net" "$@" -o "$work/$name" \
    "$here/test_net_life.c" "$dir/zeniba_net_life.c" "$rt/zeniba_net_ops.c" "$rt/zeniba_ops.c"
}

RUN_TIMEOUT_S=${RUN_TIMEOUT_S:-120}
run() { # name, environment...
  local name=$1 rc=0; shift
  env "$@" timeout -k 5 "$RUN_TIMEOUT_S" "$work/$name" > "$work/$name.log" 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    if [ "$name" = sanitized ]; then cat "$work/$name.log"; fi
    echo "ok   build $name (status 0)"
  else
    cat "$work/$name.log"
    if [ "$rc" -eq 124 ]; then
      echo "FAIL build $name timed out after ${RUN_TIMEOUT_S} s (exit 124)"
    else
      echo "FAIL build $name (exit $rc)"
    fi
    status=1
  fi
}

build sanitized "$rt" -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
run sanitized ASAN_OPTIONS=detect_leaks=1
build thread "$rt" -O1 -g -fsanitize=thread
run thread TSAN_OPTIONS=halt_on_error=1
build plain "$rt" -O2
run plain

for m in $(seq 1 "${#mutants[@]}"); do
  expect=${mutants[m-1]%%|*}
  edit=${mutants[m-1]#*|}
  dir="$work/mutant$m-src"
  mkdir -p "$dir"
  cp "$rt/zeniba_net_life.h" "$dir/"
  sed "$edit" "$rt/zeniba_net_life.c" > "$dir/zeniba_net_life.c"
  if cmp -s "$rt/zeniba_net_life.c" "$dir/zeniba_net_life.c"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m" "$dir" -Wno-unused-variable -Wno-unused-function -Wno-unused-parameter -Wno-unused-but-set-variable -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all
  rc=0
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 "$RUN_TIMEOUT_S" "$work/mutant$m" \
    > "$work/mutant$m.log" 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    cat "$work/mutant$m.log"
    echo "FAIL mutant $m was not caught"; status=1
  elif [ "$rc" -eq 124 ]; then
    cat "$work/mutant$m.log"
    echo "FAIL mutant $m timed out after ${RUN_TIMEOUT_S} s (exit 124)"; status=1
  elif grep -q "^FAIL $expect" "$work/mutant$m.log"; then
    echo "ok   mutant $m caught by: $expect"
  else
    cat "$work/mutant$m.log"
    echo "FAIL mutant $m failed elsewhere"; status=1
  fi
done

if [ "$status" -eq 0 ]; then
  echo "net life host tests: ok"
fi
exit "$status"
