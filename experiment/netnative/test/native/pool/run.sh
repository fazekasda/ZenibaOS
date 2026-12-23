#!/usr/bin/env bash
# K06: build and run the receive pool host tests.
#
# usage: run.sh <firmware/net> <pinned lwIP source tree> <lwipopts directory> <work directory>
#
# Builds test_pool.c with firmware/net/tcp_rx.c, tcp_connect.c and the
# unmodified lwIP core twice, with AddressSanitizer and
# UndefinedBehaviorSanitizer and optimised without them, and runs both. The
# lwIP options (pool/include) take the pool size and the out-of-order limit
# from firmware/net/znet_pools.h. Then plants each mutant below into a copy of
# that header and requires the named case to fail it. Last, measures a
# download over a lossy link with several out-of-order limits and prints the
# times as notes. Writes only below the work directory.
set -euo pipefail

net=$1
lwip=$2
opts=$3
work=$4
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}

unread="two unread streams of small segments leave room for DNS and another stream"
ooseq="segments out of order on every connection leave room for DNS"

# Each mutant: the case that must catch it, then a sed expression on znet_pools.h.
mutants=(
  "$unread|s/^#define PBUF_POOL_SIZE .*/#define PBUF_POOL_SIZE 16/"
  "$ooseq|/^#define TCP_OOSEQ_PBUFS_LIMIT(pcb) /d"
  "$ooseq|s/^#define TCP_OOSEQ_PBUFS_LIMIT(pcb) .*/#define TCP_OOSEQ_PBUFS_LIMIT(pcb) 2u/"
  "$ooseq|s/^#define TCP_OOSEQ_PBUFS_LIMIT(pcb) .*/#define TCP_OOSEQ_PBUFS_LIMIT(pcb) ZN_OOSEQ_PBUFS/"
)

mkdir -p "$work"
mapfile -t srcs < <(find "$lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                    find "$lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort)
test "${#srcs[@]}" -gt 15

common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation
        -I "$opts" -I "$here/../../lwip/include" -I "$lwip/src/include")

build() { # name, directory of znet_pools.h, extra flags...
  local name=$1 pools=$2; shift 2
  "$cc" "${common[@]}" -I "$pools" -I "$net" "$@" -o "$work/$name" "$here/test_pool.c" \
    "$net/tcp_rx.c" "$net/tcp_connect.c" "${srcs[@]}"
}

status=0
RUN_TIMEOUT_S=${RUN_TIMEOUT_S:-300}
run() { # name, environment...
  local name=$1 rc=0; shift
  env "$@" timeout -k 5 "$RUN_TIMEOUT_S" "$work/$name" > "$work/$name.log" 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    if [ "$name" = sanitized ]; then grep -v '^case \|^note ' "$work/$name.log"; fi
    grep '^note ' "$work/$name.log" | sed "s/^note /note $name /" || true
    echo "ok   build $name (status 0)"
  else
    cat "$work/$name.log"
    echo "FAIL build $name (exit $rc)"; status=1
  fi
}

build sanitized "$net" -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
run sanitized ASAN_OPTIONS=detect_leaks=1
build plain "$net" -O2
run plain

for m in $(seq 1 "${#mutants[@]}"); do
  entry=${mutants[m-1]}
  expect=${entry%%|*}
  edit=${entry#*|}
  dir="$work/mutant$m-src"
  mkdir -p "$dir"
  sed "$edit" "$net/znet_pools.h" > "$dir/znet_pools.h"
  if cmp -s "$net/znet_pools.h" "$dir/znet_pools.h"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m" "$dir" -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all
  rc=0
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 "$RUN_TIMEOUT_S" "$work/mutant$m" \
    > "$work/mutant$m.log" 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    cat "$work/mutant$m.log"
    echo "FAIL mutant $m was not caught"; status=1
  elif grep -q "^FAIL $expect:" "$work/mutant$m.log"; then
    echo "ok   mutant $m caught by: $expect"
  else
    cat "$work/mutant$m.log"
    echo "FAIL mutant $m failed elsewhere (exit $rc)"; status=1
  fi
done

# The throughput cost of the limit. A measurement, not a check: the image's
# shared room, smaller and larger ones, 2 for each connection, and lwIP's
# default without a limit.
for limit in shared room4 room5 2-each unlimited; do
  dir="$work/loss-$limit-src"
  mkdir -p "$dir"
  case $limit in
    shared) edit="" ;;
    room*) edit="s/^#define ZN_OOSEQ_PBUFS .*/#define ZN_OOSEQ_PBUFS ${limit#room}/" ;;
    2-each) edit="s/^#define TCP_OOSEQ_PBUFS_LIMIT(pcb) .*/#define TCP_OOSEQ_PBUFS_LIMIT(pcb) 2u/" ;;
    unlimited) edit="/^#define TCP_OOSEQ_PBUFS_LIMIT(pcb) /d" ;;
  esac
  sed "$edit" "$net/znet_pools.h" > "$dir/znet_pools.h"
  build "loss-$limit" "$dir" -O2
  if timeout -k 5 "$RUN_TIMEOUT_S" "$work/loss-$limit" loss > "$work/loss-$limit.log" 2>&1; then
    sed "s/^/note out of order $limit: /" "$work/loss-$limit.log"
  else
    cat "$work/loss-$limit.log"
    echo "FAIL loss measurement, $limit"; status=1
  fi
done

if [ "$status" -eq 0 ]; then
  echo "pool host tests: ok"
fi
exit "$status"
