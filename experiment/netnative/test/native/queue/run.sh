#!/usr/bin/env bash
# N11: build and run the command queue host tests.
#
# usage: run.sh <directory holding queue.c, queue.h and net_abi.h> <work directory>
#
# Builds test_queue.c with firmware/net/queue.c three times: with
# AddressSanitizer and UndefinedBehaviorSanitizer, with ThreadSanitizer, and
# optimised without sanitizers. Then plants each mutant below into a copy of
# queue.c and requires the named case to fail it. Writes only below the work
# directory.
set -euo pipefail

net=$1
work=$2
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}

# Each mutant: the case that must catch it, then a sed expression on queue.c.
mutants=(
  "a close during a copy retires the index only after the copy|s/if (publish \&\& !q->stopping \&\& is_open(q, \&e->command.identity)) {/if (publish \&\& !q->stopping) {/"
  "a close during a copy retires the index only after the copy|s/held = 1;/held = 0;/"
  "a full ring refuses, frees and still takes a close|s/q->ops.release(q->ops.ctx, bytes, cmd->length);/;/"
  "stop refuses, closes, drops and reports STOPPED once|s/q->indices\[i\].state = ZN_QUEUE_INDEX_CLOSING;/;/"
  "a stale close at a reused index changes nothing|s/if (x->state != ZN_QUEUE_INDEX_EMPTY \&\& same_identity(\&x->identity, identity)) {/if (x->state != ZN_QUEUE_INDEX_EMPTY) {/"
  "commands come out in reserve order with their bytes|s/ZN_QUEUE_MEMCPY(t->bytes, src, t->length);/ZN_QUEUE_MEMCPY(t->bytes, src, t->length - 1u);/"
  "an abort frees its descriptor at once and keeps reserve order|s/before(e->order, oldest->order)/0/"
  "a close during a copy retires the index only after the copy|s/} else if (x->state == ZN_QUEUE_INDEX_EMPTY) {/} else if (x->state != ZN_QUEUE_INDEX_OPEN) {/"
)

mkdir -p "$work"
common=(-std=gnu11 -Wall -Wextra -Werror -pthread)

build() { # name, queue source directory, extra flags...
  local name=$1 dir=$2; shift 2
  "$cc" "${common[@]}" -I "$dir" -I "$net" "$@" -o "$work/$name" "$here/test_queue.c"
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

build sanitized "$net" -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
run sanitized ASAN_OPTIONS=detect_leaks=1
build thread "$net" -O1 -g -fsanitize=thread
run thread TSAN_OPTIONS=halt_on_error=1
build plain "$net" -O2
run plain

for m in $(seq 1 "${#mutants[@]}"); do
  expect=${mutants[m-1]%%|*}
  edit=${mutants[m-1]#*|}
  dir="$work/mutant$m-src"
  mkdir -p "$dir"
  cp "$net/queue.h" "$dir/"
  sed "$edit" "$net/queue.c" > "$dir/queue.c"
  if cmp -s "$net/queue.c" "$dir/queue.c"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m" "$dir" -Wno-unused-variable -Wno-unused-function -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all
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
  echo "queue host tests: ok"
fi
exit "$status"
