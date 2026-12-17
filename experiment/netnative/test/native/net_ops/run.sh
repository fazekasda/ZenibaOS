#!/usr/bin/env bash
# N12: build and run the readiness watch host tests.
#
# usage: run.sh <firmware/runtime> <firmware/net> <work directory>
#
# Builds test_net_ops.c with zeniba_net_ops.c and zeniba_ops.c three times:
# with AddressSanitizer and UndefinedBehaviorSanitizer, with ThreadSanitizer,
# and optimised without sanitizers. Then plants each mutant below into a copy
# of zeniba_net_ops.c and requires the named case to fail it. Writes only
# below the work directory.
set -euo pipefail

rt=$1
net=$2
work=$3
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}

# Each mutant: the case that must catch it, then a sed expression on
# zeniba_net_ops.c.
mutants=(
  "three reports coalesce into one signal|s/    if (w->outstanding) {/    if (0) {/"
  "three reports coalesce into one signal|s/r->bits |= bits;/r->bits = bits;/"
  "a report during dispatch is taken, a later one signals again|/The acknowledgement/{n;s/w->outstanding = false;/;/}"
  "a partial take rearms the watch|/The acknowledgement/,/claim_signal/s/if (owner_pending(slot, generation)) {/if (0) {/"
  "a stale signal releases the watch and keeps the bits|s/    if (rc == ZO_STALE) {/    if (0) {/"
  "unrelated timer, IPC and native cancels leave the watch|s/if ((w->state == WATCH_LIVE || w->state == WATCH_RESERVED) \&\& w->handle == handle) {/if (w->state == WATCH_LIVE || w->state == WATCH_RESERVED) {/"
  "unrelated timer, IPC and native cancels leave the watch|s/if (kind != ZO_KIND_NATIVE || slot >= ZO_SLOTS) {/if (slot >= ZO_SLOTS) {/"
  "stale identities change nothing|s/if (!r->tracked || !same_identity(\&r->identity, id)) {/if (!r->tracked) {/"
  "an interleaved reservation keeps the winner|/^zn_status_t zno_reserve_watch/,/^}/s/    if (busy) {/    if (0) {/"
  "a dead reservation or watch is reclaimed|s/        if (zo_live(seen.handle, slot, generation)) {/        if (1) {/"
  "a dead reservation or watch is reclaimed|/^static bool owner_busy/,/^}/s/            memset(w, 0, sizeof(\*w));/            ;/"
  "a cancelled reservation frees the owner, also across reset|s/if ((w->state == WATCH_LIVE || w->state == WATCH_RESERVED) \&\& w->handle == handle) {/if (w->state == WATCH_LIVE \&\& w->handle == handle) {/"
  "an interleaved reservation keeps the winner|s/    bool busy = holds(x, generation);/    bool busy = false;/"
  "IPC and timer handles are refused as watches|/^zn_status_t zno_watch/,/^}/s/if (w->generation == generation \&\& w->handle == handle) {/if (1) {/"
  "IPC and timer handles are refused as watches|s/generation == 0 || !zo_live(handle, slot, generation)) {/generation == 0) {/"
)

mkdir -p "$work"
common=(-std=gnu11 -Wall -Wextra -Werror -pthread)

build() { # name, net ops source directory, extra flags...
  local name=$1 dir=$2; shift 2
  "$cc" "${common[@]}" -I "$dir" -I "$rt" -I "$net" "$@" -o "$work/$name" \
    "$here/test_net_ops.c" "$dir/zeniba_net_ops.c" "$rt/zeniba_ops.c"
}

status=0
# Every run is bounded. The test writes unbuffered, so the log of a run
# that timed out still shows the last case that passed.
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
  cp "$rt/zeniba_net_ops.h" "$dir/"
  sed "$edit" "$rt/zeniba_net_ops.c" > "$dir/zeniba_net_ops.c"
  if cmp -s "$rt/zeniba_net_ops.c" "$dir/zeniba_net_ops.c"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m" "$dir" -Wno-unused-variable -Wno-unused-function -Wno-unused-parameter -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all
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
  echo "net ops host tests: ok"
fi
exit "$status"
