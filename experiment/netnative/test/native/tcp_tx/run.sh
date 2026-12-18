#!/usr/bin/env bash
# N32: build and run the TCP send host tests.
#
# usage: run.sh <firmware/net> <pinned lwIP source tree> <lwipopts directory> <work directory>
#
# Builds test_tcp_tx.c with firmware/net/tcp_tx.c, tcp_connect.c (N30, which
# opens the streams) and the unmodified lwIP core twice, with
# AddressSanitizer and UndefinedBehaviorSanitizer and optimised without
# them, and runs both. The lwIP options are the N07 harness's
# (experiment/netnative/test/lwip/include). Then plants each mutant below
# into a copy of tcp_tx.c and requires the named case to fail it. Last,
# compiles tcp_tx.c for the Cortex-M33 if arm-none-eabi-gcc is on PATH.
# Writes only below the work directory.
set -euo pipefail

net=$1
lwip=$2
opts=$3
work=$4
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}

# Each mutant: the case that must catch it, then a sed expression on tcp_tx.c.
mutants=(
  "short writes take what fits and one ACK wakes the writer|/tx->full++;/{n;s/tx->armed = 1;/(void)0;/}"
  "segment exhaustion with space left refuses, repeats and resumes once|/tx->mem++;/{n;s/tx->armed = 1;/(void)0;/}"
  "segment exhaustion with space left refuses, repeats and resumes once|s/    if (!tx->armed || pcb == NULL || !room(pcb))/    if (!tx->armed || pcb == NULL)/"
  "a failed flush after an accepted write never reports the bytes as unsent|s/^    if (tcp_do_output_nagle(pcb))\$/    if (tcp_do_output_nagle(pcb) \&\& tcp_output(pcb) != ERR_OK)\n        return ZN_STATUS_IO;\n    if (0)/"
  "a failed flush after an accepted write never reports the bytes as unsent|s/^        err = tcp_output(pcb);\$/        err = ERR_OK;/"
  "short writes take what fits and one ACK wakes the writer|s/^    tx->in_flight += n;\$/    (void)0;/"
  "an unarmed stream gets no wake and len 0 calls nothing|s/^        n = tx->in_flight; .*\$/        (void)0;/"
  "an unarmed stream gets no wake and len 0 calls nothing|s/if (n > 0 \&\& tx->in_flight == 0)/if (tx->in_flight == 0)/"
  "short writes take what fits and one ACK wakes the writer|s/^    uint32_t n = tcp_sndbuf(pcb);\$/    if (len == 0)\n        return ZN_STATUS_OK;\n    uint32_t n = tcp_sndbuf(pcb);/"
)

mkdir -p "$work"
mapfile -t srcs < <(find "$lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                    find "$lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort)
test "${#srcs[@]}" -gt 15

common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation
        -I "$opts" -I "$net" -I "$lwip/src/include"
        -Wl,--wrap=mem_malloc,--wrap=mem_free,--wrap=memp_malloc,--wrap=memp_free)

build() { # name, tcp_tx.c, extra flags...
  local name=$1 src=$2; shift 2
  "$cc" "${common[@]}" "$@" -o "$work/$name" "$here/test_tcp_tx.c" "$src" \
    "$net/tcp_connect.c" "$net/queue.c" "${srcs[@]}"
}

status=0
RUN_TIMEOUT_S=${RUN_TIMEOUT_S:-300}
run() { # name, environment...
  local name=$1 rc=0; shift
  env "$@" timeout -k 5 "$RUN_TIMEOUT_S" "$work/$name" > "$work/$name.log" 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    if [ "$name" = sanitized ]; then grep -v '^note ' "$work/$name.log"; fi
    grep '^note ' "$work/$name.log" | sed "s/^note /note $name /" || true
    echo "ok   build $name (status 0)"
  else
    cat "$work/$name.log"
    echo "FAIL build $name (exit $rc)"; status=1
  fi
}

build sanitized "$net/tcp_tx.c" -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
run sanitized ASAN_OPTIONS=detect_leaks=1
build plain "$net/tcp_tx.c" -O2
run plain

for m in $(seq 1 "${#mutants[@]}"); do
  expect=${mutants[m-1]%%|*}
  edit=${mutants[m-1]#*|}
  dir="$work/mutant$m-src"
  mkdir -p "$dir"
  sed "$edit" "$net/tcp_tx.c" > "$dir/tcp_tx.c"
  if cmp -s "$net/tcp_tx.c" "$dir/tcp_tx.c"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m" "$dir/tcp_tx.c" -Wno-unused-variable -Wno-unused-function \
    -Wno-unused-but-set-variable -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all
  rc=0
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 "$RUN_TIMEOUT_S" "$work/mutant$m" \
    > "$work/mutant$m.log" 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    cat "$work/mutant$m.log"
    echo "FAIL mutant $m was not caught"; status=1
  elif grep -q "^FAIL $expect" "$work/mutant$m.log"; then
    echo "ok   mutant $m caught by: $expect"
  else
    cat "$work/mutant$m.log"
    echo "FAIL mutant $m failed elsewhere (exit $rc)"; status=1
  fi
done

if command -v arm-none-eabi-gcc > /dev/null; then
  if arm-none-eabi-gcc -std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter -Wno-address \
       -mcpu=cortex-m33 -mthumb -mfloat-abi=soft -Os -I "$opts" -I "$net" -I "$lwip/src/include" \
       -c "$net/tcp_tx.c" -o "$work/tcp_tx.arm.o"; then
    echo "ok   arm compile ($(arm-none-eabi-size -B "$work/tcp_tx.arm.o" | awk 'NR==2 {print "tcp_tx text " $1 " data " $2 " bss " $3}'))"
  else
    echo "FAIL arm compile"; status=1
  fi
fi

if [ "$status" -eq 0 ]; then
  echo "tcp tx host tests: ok"
fi
exit "$status"
