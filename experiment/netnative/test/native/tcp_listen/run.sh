#!/usr/bin/env bash
# N54: build and run the TCP listener host tests.
#
# usage: run.sh <firmware/net> <pinned lwIP source tree> <lwipopts directory> <work directory>
#
# Builds test_tcp_listen.c with firmware/net/tcp_listen.c, tcp_rx.c,
# tcp_close.c, tcp_connect.c and the unmodified lwIP core twice, with
# AddressSanitizer and UndefinedBehaviorSanitizer and optimised without
# them, and runs both. The lwIP options are the N07 harness's
# (experiment/netnative/test/lwip/include) with more TCP PCBs, because the
# clients live on the same stack. Then plants each mutant below into a copy
# of tcp_listen.c (or tcp_rx.c) and requires the named case to fail it.
# Last, compiles tcp_listen.c and tcp_rx.c for the Cortex-M33 if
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
  "tcp_listen.c|backlog counts half-open and queued connections|s/^    tcp_backlog_delayed(pcb);/    (void)0;/"
  "tcp_listen.c|accept hands a stream to N31 and N33 closes it|s/^    tcp_backlog_accepted(q.pcb);/    (void)0;/"
  "tcp_listen.c|closing a listener aborts half-open handshakes and frees the port|s/^        abort_half_open(t, lpcb);/        (void)0;/"
  "tcp_listen.c|collisions are refused without affecting established users|/^static int port_listened/,/^}/s/^            return 1;/            (void)0;/"
  "tcp_listen.c|collisions are refused without affecting established users|s/if (other == 0 || other == address)/if (other == address)/"
  "tcp_listen.c|late accept, recv and err callbacks touch nothing|s/if (e->token != token || e->pcb == NULL || e->info.state != ZN_TCP_LISTEN_OPEN)/if (e->pcb == NULL)/"
  "tcp_listen.c|a reset while queued removes one connection and keeps the rest|s/if (q->token != token || q->pcb == NULL || (pcb != NULL \&\& q->pcb != pcb))/if (q->pcb == NULL)/"
  "tcp_listen.c|a reset while queued removes one connection and keeps the rest|/^static void queue_remove/,/^}/s/^        queued_install(\&e->queue\[k\]);/        (void)0;/"
  "tcp_listen.c|data and FIN before accept reach the reader|s/^        return ERR_MEM; .*/        { pbuf_free(p); return ERR_OK; }/"
  "tcp_listen.c|data and FIN before accept reach the reader|s/^    q->fin = 1;/    (void)0;/"
  "tcp_listen.c|data and FIN before accept reach the reader|s/zn_tcp_rx_adopt_pcb(rx, stream, q.pcb, q.fin)/zn_tcp_rx_adopt_pcb(rx, stream, q.pcb, 0)/"
  "tcp_listen.c|interface and VM epochs end listeners, not accepted streams|s/e->identity.interface_epoch != interface_epoch) {/1) {/"
  "tcp_listen.c|interface and VM epochs end listeners, not accepted streams|/^uint32_t zn_tcp_listen_reset/,/^}/s/e->identity.vm_epoch == vm_epoch/0/"
  "tcp_listen.c|a port is reused while accepted streams live and in TIME_WAIT|s/^    ip_set_option(pcb, SOF_REUSEADDR);/    (void)0;/"
  "tcp_listen.c|accept hands a stream to N31 and N33 closes it|/^static void end/,/^}/s/^    queue_abort(t, e);/    (void)0;/"
  "tcp_listen.c|a refused handoff leaves the connection queued|/^zn_status_t zn_tcp_listen_accept/,/^}/s/^    if (st != ZN_STATUS_OK)\$/    if (0)/"
  "tcp_rx.c|a refused handoff leaves the connection queued|/^zn_status_t zn_tcp_rx_adopt_pcb/,/^}/s/^    if (e->info.state != ZN_TCP_RX_FREE)\$/    if (0)/"
  "tcp_rx.c|data and FIN before accept reach the reader|/^zn_status_t zn_tcp_rx_adopt_pcb/,/^}/s/(void)tcp_process_refused_data(pcb);.*/(void)0;/"
  "tcp_listen.c|a connection that waits too long is aborted and gives its place back|s/^    tcp_poll(q->pcb, on_queued_poll, 1);.*/    (void)0;/"
  "tcp_listen.c|a connection that waits too long is aborted and gives its place back|s/ZN_TCP_LISTEN_WAIT_MS \/ TCP_SLOW_INTERVAL)/ZN_TCP_LISTEN_WAIT_MS)/"
)

mkdir -p "$work"
mapfile -t srcs < <(find "$lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                    find "$lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort)
test "${#srcs[@]}" -gt 15

common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation -DMEMP_NUM_TCP_PCB=24
        -I "$opts" -I "$net" -I "$lwip/src/include"
        -Wl,--wrap=mem_malloc,--wrap=mem_free,--wrap=memp_malloc,--wrap=memp_free)

build() { # name, tcp_listen.c, tcp_rx.c, extra flags...
  local name=$1 listen=$2 rxsrc=$3; shift 3
  "$cc" "${common[@]}" "$@" -o "$work/$name" "$here/test_tcp_listen.c" "$listen" "$rxsrc" \
    "$net/tcp_close.c" "$net/tcp_connect.c" "$net/queue.c" "${srcs[@]}"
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

build sanitized "$net/tcp_listen.c" "$net/tcp_rx.c" -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
run sanitized ASAN_OPTIONS=detect_leaks=1
build plain "$net/tcp_listen.c" "$net/tcp_rx.c" -O2
run plain

for m in $(seq 1 "${#mutants[@]}"); do
  entry=${mutants[m-1]}
  file=${entry%%|*}
  rest=${entry#*|}
  expect=${rest%%|*}
  edit=${rest#*|}
  dir="$work/mutant$m-src"
  mkdir -p "$dir"
  cat "$net/tcp_listen.c" > "$dir/tcp_listen.c"
  cat "$net/tcp_rx.c" > "$dir/tcp_rx.c"
  sed "$edit" "$net/$file" > "$dir/$file"
  if cmp -s "$net/$file" "$dir/$file"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m" "$dir/tcp_listen.c" "$dir/tcp_rx.c" -Wno-unused-variable \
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
  for f in tcp_listen tcp_rx; do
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
  echo "tcp listen host tests: ok"
fi
exit "$status"
