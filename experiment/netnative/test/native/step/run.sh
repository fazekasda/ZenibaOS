#!/usr/bin/env bash
# N15: build and run the core 0 driver step host tests.
#
# usage: run.sh <directory holding net_step.c, queue.c and their headers> <work directory>
#
# Builds test_step.c with firmware/net/net_step.c and queue.c three times:
# with AddressSanitizer and UndefinedBehaviorSanitizer, with
# ThreadSanitizer, and optimised without sanitizers. Then plants each mutant
# below into a copy of net_step.c and requires the named case to fail it.
# Last, compiles net_step.c and queue.c for the Cortex-M33 target if
# arm-none-eabi-gcc is on PATH. Writes only below the work directory.
set -euo pipefail

net=$1
work=$2
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}

# Each mutant: the case that must catch it, then a sed expression on net_step.c.
mutants=(
  "closes are released before completions, commands and work|s/if (item.kind != ZN_QUEUE_ITEM_CLOSE) {/if (1) {/"
  "a close during an open pass ends the index|s/^        s->ops.schedule.end(s->ops.schedule_ctx, identity->index);/;/"
  "a pass out of time resumes with next, not begin|s/if (!s->pass_open) {/if (!s->pass_open || !begun) {/"
  "an ended deadline gets no turn|s/^                s->ops.schedule.end(s->ops.schedule_ctx, work.index);/;/"
  "reentrant port completions wait for the next step|s/if (s->running) {/if (0) {/"
  "a new generation replaces the slot|s/slot->generation != generation/0/"
  "completions and commands from other cores are delivered once|s/memset(s->slots, 0, sizeof(s->slots));/;/"
  "reentrant port completions wait for the next step|/^    s->ops.port.unlock(s->ops.port_ctx);/d; s/^    s->stats.signals = signals;/    s->stats.signals = signals; for (uint16_t i = 0; i < ZN_STEP_INDICES; i++) if (copy[i].count) s->ops.engine.completion(s->ops.engine_ctx, i, copy[i].generation, copy[i].flags, 0); s->ops.port.unlock(s->ops.port_ctx);/"
  "stop releases every open identity and reports STOPPED once|s/if (!s->stopped) {/if (1) {/"
)

mkdir -p "$work"
common=(-std=gnu11 -Wall -Wextra -Werror -pthread)

build() { # name, step source directory, extra flags...
  local name=$1 dir=$2; shift 2
  "$cc" "${common[@]}" -I "$dir" -I "$net" "$@" -o "$work/$name" "$here/test_step.c"
}

status=0
RUN_TIMEOUT_S=${RUN_TIMEOUT_S:-120}
run() { # name, environment...
  local name=$1 rc=0; shift
  env "$@" timeout -k 5 "$RUN_TIMEOUT_S" "$work/$name" > "$work/$name.log" 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    if [ "$name" = sanitized ]; then cat "$work/$name.log"; fi
    grep '^note ' "$work/$name.log" | sed "s/^note /note $name /" || true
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
  cp "$net/net_step.h" "$dir/"
  sed "$edit" "$net/net_step.c" > "$dir/net_step.c"
  if cmp -s "$net/net_step.c" "$dir/net_step.c"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m" "$dir" -Wno-unused-variable -Wno-unused-function -Wno-unused-but-set-variable \
    -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all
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

if command -v arm-none-eabi-gcc > /dev/null; then
  for f in net_step queue; do
    arm-none-eabi-gcc -std=gnu11 -Wall -Wextra -Werror -mcpu=cortex-m33 -mthumb -Os \
      -ffreestanding -I "$net" -c "$net/$f.c" -o "$work/$f.arm.o"
  done
  echo "ok   arm compile ($(arm-none-eabi-size -B "$work/net_step.arm.o" | awk 'NR==2 {print "net_step text " $1 " data " $2 " bss " $3}'))"
fi

if [ "$status" -eq 0 ]; then
  echo "step host tests: ok"
fi
exit "$status"
