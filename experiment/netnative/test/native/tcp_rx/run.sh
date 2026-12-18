#!/usr/bin/env bash
# N31: build and run the TCP receive host tests.
#
# usage: run.sh <firmware/net> <pinned lwIP source tree> <lwipopts directory> <work directory>
#
# Builds test_tcp_rx.c with firmware/net/tcp_rx.c, tcp_connect.c and the
# unmodified lwIP core twice, with AddressSanitizer and
# UndefinedBehaviorSanitizer and optimised without them, and runs both. The
# lwIP options are the N07 harness's (experiment/netnative/test/lwip/include).
# Then plants each mutant below into a copy of tcp_rx.c and requires the
# named case to fail it. Last, compiles tcp_rx.c for the Cortex-M33 if
# arm-none-eabi-gcc is on PATH. Writes only below the work directory.
set -euo pipefail

net=$1
lwip=$2
opts=$3
work=$4
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}

# Each mutant: the case that must catch it, then a sed expression on tcp_rx.c.
mutants=(
  "credit returns only for bytes read and the peer waits for it|s/^        rx->kept++;/        rx->kept++; tcp_recved(pcb, p->tot_len);/"
  "credit returns only for bytes read and the peer waits for it|s/^            give_credit(e->pcb, got);/            (void)got;/"
  "an oversized chain is kept, later chains wait and resume on read|s/if (e->info.queued + p->tot_len > rx->stream_max ||/if (e->info.queued + p->tot_len > rx->stream_max + 0x10000u ||/"
  "retention stays within stream and pool bounds with stalled readers|s/^                rx->pool_pbufs + clen > rx->pool_pbufs_max) {/                0) {/"
  "an oversized chain is kept, later chains wait and resume on read|s/^            e->chain = p; .*/            rx->refused++; return ERR_MEM;/"
  "an oversized chain is kept, later chains wait and resume on read|s/^            if (e->pcb->refused_data != NULL)\$/            if (0)/"
  "EOF follows queued bytes and repeats|/^zn_status_t zn_tcp_rx_read/,/^}/s/^    if (e->chain != NULL) {\$/    if (e->info.fin) return ZN_STATUS_OK;\n    if (e->chain != NULL) {/"
  "peer_fin and refused data before take reach the reader|s/e->info.fin = result.peer_fin ? 1 : 0;/e->info.fin = 0;/"
  "peer_fin and refused data before take reach the reader|/^zn_status_t zn_tcp_rx_adopt/,/^}/s/(void)tcp_process_refused_data(pcb);.*/(void)0;/"
  "a reset after queued bytes reads the bytes, then CLOSED|/^static void on_err/,/^}/s/^    e->pcb = NULL;/    (void)0;/"
  "late callbacks after release and reuse touch nothing|s/if (e->token != token || e->pcb == NULL || (pcb != NULL \&\& e->pcb != pcb))/if (e->pcb == NULL)/"
  "sent and poll reach N32 hooks; cancel, interface and VM epoch end streams|s/e->identity.interface_epoch != interface_epoch) {/1) {/"
  "sent and poll reach N32 hooks; cancel, interface and VM epoch end streams|s/^    tcp_sent(pcb, on_sent);/    (void)0;/"
  "cleanup under pool and heap pressure frees every pbuf and PCB|/^zn_status_t zn_tcp_rx_release/,/^}/s/^    drop_chain(rx, e);/    (void)0;/"
)

mkdir -p "$work"
mapfile -t srcs < <(find "$lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                    find "$lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort)
test "${#srcs[@]}" -gt 15

common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation
        -I "$opts" -I "$net" -I "$lwip/src/include"
        -Wl,--wrap=mem_malloc,--wrap=mem_free,--wrap=memp_malloc,--wrap=memp_free)

build() { # name, tcp_rx.c, extra flags...
  local name=$1 src=$2; shift 2
  "$cc" "${common[@]}" "$@" -o "$work/$name" "$here/test_tcp_rx.c" "$src" \
    "$net/tcp_connect.c" "$net/tcp_tx.c" "$net/queue.c" "${srcs[@]}"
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

build sanitized "$net/tcp_rx.c" -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
run sanitized ASAN_OPTIONS=detect_leaks=1
build plain "$net/tcp_rx.c" -O2
run plain

for m in $(seq 1 "${#mutants[@]}"); do
  expect=${mutants[m-1]%%|*}
  edit=${mutants[m-1]#*|}
  dir="$work/mutant$m-src"
  mkdir -p "$dir"
  sed "$edit" "$net/tcp_rx.c" > "$dir/tcp_rx.c"
  if cmp -s "$net/tcp_rx.c" "$dir/tcp_rx.c"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m" "$dir/tcp_rx.c" -Wno-unused-variable -Wno-unused-function \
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
       -c "$net/tcp_rx.c" -o "$work/tcp_rx.arm.o"; then
    echo "ok   arm compile ($(arm-none-eabi-size -B "$work/tcp_rx.arm.o" | awk 'NR==2 {print "tcp_rx text " $1 " data " $2 " bss " $3}'))"
  else
    echo "FAIL arm compile"; status=1
  fi
fi

if [ "$status" -eq 0 ]; then
  echo "tcp rx host tests: ok"
fi
exit "$status"
