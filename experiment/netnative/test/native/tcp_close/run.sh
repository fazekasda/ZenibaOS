#!/usr/bin/env bash
# N33: build and run the TCP close host tests.
#
# usage: run.sh <firmware/net> <pinned lwIP source tree> <lwipopts directory> <work directory>
#
# Builds test_tcp_close.c with firmware/net/tcp_close.c, tcp_rx.c,
# tcp_connect.c, tcp_tx.c and the unmodified lwIP core twice, with
# AddressSanitizer and UndefinedBehaviorSanitizer and optimised without
# them, and runs both. The lwIP options are the N07 harness's
# (experiment/netnative/test/lwip/include). Then plants each mutant below
# into a copy of tcp_close.c (or tcp_rx.c) and requires the named case to
# fail it. Last, compiles tcp_close.c for the Cortex-M33 if
# arm-none-eabi-gcc is on PATH. Writes only below the work directory.
set -euo pipefail

net=$1
lwip=$2
opts=$3
work=$4
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}

# Each mutant: the file, the case that must catch it, then a sed expression.
mutants=(
  "tcp_close.c|a refused close waits, consumes data and retries|/^static int try_close/,/^}/s/^    detach(pcb);/    (void)0;/"
  "tcp_close.c|a refused close waits, consumes data and retries|s/^            tcp_recved(pcb, p->tot_len);/            (void)0;/"
  "tcp_close.c|a close refused until the deadline is aborted|s/if (now_ms - s->started_ms >= s->timeout_ms) {/if (now_ms - s->started_ms > s->timeout_ms) {/"
  "tcp_close.c|a peer reset while the close waits frees the slot once|/^static void on_err/,/^}/s/^    free_slot(c, s);/    (void)0;/"
  "tcp_close.c|a peer reset while the close waits frees the slot once|s/^    tcp_err(s->pcb, on_err);/    (void)0;/"
  "tcp_close.c|stale callbacks after a finished close touch nothing|s/if (s->token != token || s->pcb == NULL || (pcb != NULL \&\& s->pcb != pcb))/if (s->pcb == NULL)/"
  "tcp_close.c|simultaneous stop: interface, VM reset and closes together|/^uint32_t zn_tcp_close_interface/,/^}/s/s->interface_epoch != interface_epoch/s->interface_epoch == interface_epoch/"
  "tcp_close.c|simultaneous stop: interface, VM reset and closes together|/^uint32_t zn_tcp_close_reset/,/^}/s/s->vm_epoch != vm_epoch/1/"
  "tcp_close.c|no free slot: a refused close is aborted at once|s/^    abort_pcb(c, pcb);\$/    (void)pcb;/"
  "tcp_close.c|forced abort of open, lost and ended streams|/^zn_status_t zn_tcp_close_abort/,/^}/s/^        abort_pcb(c, pcb);/        (void)try_close(c, pcb);/"
  "tcp_close.c|a refused close waits, consumes data and retries|/^uint32_t zn_tcp_close_poll/,/^}/s/^            install(s);/            (void)0;/"
  "tcp_close.c|arguments, stale and repeated close|s/if (timeout_ms == 0 || timeout_ms > ZN_TCP_CLOSE_TIMEOUT_MAX)/if (timeout_ms > ZN_TCP_CLOSE_TIMEOUT_MAX)/"
  "tcp_close.c|a closed connection to a silent peer is freed at the deadline|s/^    linger(c, now_ms, 0);/    (void)0;/"
  "tcp_close.c|a peer that answers and takes nothing is cut at the deadline|s/now_ms - l->progress_ms >= ZN_TCP_CLOSE_STALL_MS/0/"
  "tcp_close.c|a slow peer that acknowledges gets all its bytes after the close|s/^                l->progress_ms = now_ms;\$/                (void)0;/"
  "tcp_close.c|a close that only trickles ends at the longest time allowed|s/now_ms - l->closed_ms >= ZN_TCP_CLOSE_LINGER_MS/0/"
  "tcp_close.c|open, half-closed and half-open connections are never cut|s/if ((pcb->flags \& TF_RXCLOSED) == 0)/if (0)/"
  "tcp_close.c|a PCB used again starts its own deadline|s/return l->pcb == pcb .*;/return l->pcb == pcb;/"
  "tcp_close.c|a stop cuts every closed connection at once and no open one|/^uint32_t zn_tcp_close_cut/,/^}/s/linger(c, 0, 1)/0/"
  "tcp_close.c|a closed connection's deadline crosses the millisecond wrap|s/now_ms - l->progress_ms >= ZN_TCP_CLOSE_STALL_MS/now_ms >= l->progress_ms + ZN_TCP_CLOSE_STALL_MS/"
  "tcp_rx.c|arguments, stale and repeated close|/^zn_status_t zn_tcp_rx_detach/,/^}/s/^        detach(pcb);/        (void)0;/"
  "tcp_rx.c|unread bytes turn the close into a reset|/^zn_status_t zn_tcp_rx_detach/,/^}/s/^    drop_chain(rx, e);/    (void)0;/"
)

mkdir -p "$work"
mapfile -t srcs < <(find "$lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                    find "$lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort)
test "${#srcs[@]}" -gt 15

common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation
        -I "$opts" -I "$net" -I "$lwip/src/include"
        -Wl,--wrap=mem_malloc,--wrap=mem_free,--wrap=memp_malloc,--wrap=memp_free,--wrap=tcp_close)

build() { # name, tcp_close.c, tcp_rx.c, extra flags...
  local name=$1 close=$2 rxsrc=$3; shift 3
  "$cc" "${common[@]}" "$@" -o "$work/$name" "$here/test_tcp_close.c" "$close" "$rxsrc" \
    "$net/tcp_connect.c" "$net/tcp_tx.c" "$net/queue.c" "${srcs[@]}"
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

build sanitized "$net/tcp_close.c" "$net/tcp_rx.c" -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
run sanitized ASAN_OPTIONS=detect_leaks=1
build plain "$net/tcp_close.c" "$net/tcp_rx.c" -O2
run plain

for m in $(seq 1 "${#mutants[@]}"); do
  entry=${mutants[m-1]}
  file=${entry%%|*}
  rest=${entry#*|}
  expect=${rest%%|*}
  edit=${rest#*|}
  dir="$work/mutant$m-src"
  mkdir -p "$dir"
  cat "$net/tcp_close.c" > "$dir/tcp_close.c"
  cat "$net/tcp_rx.c" > "$dir/tcp_rx.c"
  sed "$edit" "$net/$file" > "$dir/$file"
  if cmp -s "$net/$file" "$dir/$file"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m" "$dir/tcp_close.c" "$dir/tcp_rx.c" -Wno-unused-variable \
    -Wno-unused-function -Wno-unused-but-set-variable -O1 -g \
    -fsanitize=address,undefined -fno-sanitize-recover=all
  rc=0
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 "$RUN_TIMEOUT_S" "$work/mutant$m" \
    > "$work/mutant$m.log" 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    cat "$work/mutant$m.log"
    echo "FAIL mutant $m was not caught"; status=1
  elif grep -q "^FAIL $expect" "$work/mutant$m.log"; then
    echo "ok   mutant $m caught by: $expect"
  elif ! grep -q '^FAIL ' "$work/mutant$m.log" &&
       grep -q 'ERROR: AddressSanitizer' "$work/mutant$m.log" &&
       [ "$(grep '^case ' "$work/mutant$m.log" | tail -n 1)" = "case $expect" ]; then
    # The sanitizer stopped the run inside the expected case.
    echo "ok   mutant $m caught by: $expect (sanitizer)"
  else
    cat "$work/mutant$m.log"
    echo "FAIL mutant $m failed elsewhere (exit $rc)"; status=1
  fi
done

if command -v arm-none-eabi-gcc > /dev/null; then
  for f in tcp_close tcp_rx; do
    if arm-none-eabi-gcc -std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter -Wno-address \
         -mcpu=cortex-m33 -mthumb -mfloat-abi=soft -Os -I "$opts" -I "$net" -I "$lwip/src/include" \
         -c "$net/$f.c" -o "$work/$f.arm.o"; then
      echo "ok   arm compile ($(arm-none-eabi-size -B "$work/$f.arm.o" | awk -v f="$f" 'NR==2 {print f " text " $1 " data " $2 " bss " $3}'))"
    else
      echo "FAIL arm compile $f"; status=1
    fi
  done
fi

if [ "$status" -eq 0 ]; then
  echo "tcp close host tests: ok"
fi
exit "$status"
