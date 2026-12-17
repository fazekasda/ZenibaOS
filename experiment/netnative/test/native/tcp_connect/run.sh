#!/usr/bin/env bash
# N30: build and run the TCP connect host tests.
#
# usage: run.sh <firmware/net> <pinned lwIP source tree> <lwipopts directory> <work directory>
#
# Builds test_tcp_connect.c with firmware/net/tcp_connect.c and the
# unmodified lwIP core twice, with AddressSanitizer and
# UndefinedBehaviorSanitizer and optimised without them, and runs both. The
# lwIP options are the N07 harness's (experiment/netnative/test/lwip/include).
# Then plants each mutant below into a copy of tcp_connect.c and requires the
# named case to fail it. Last, compiles tcp_connect.c for the Cortex-M33 if
# arm-none-eabi-gcc is on PATH. Writes only below the work directory.
set -euo pipefail

net=$1
lwip=$2
opts=$3
work=$4
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}

# Each mutant: the case that must catch it, then a sed expression on tcp_connect.c.
mutants=(
  "late callbacks after cancel and reuse touch nothing|s/if (e->token != token || e->pcb == NULL)/if (e->pcb == NULL)/"
  "the deadline ends a connect on the exact millisecond across the wrap|s/(int32_t)(now_ms - e->started_ms) >= (int32_t)e->timeout_ms/now_ms >= e->started_ms + e->timeout_ms/"
  "the deadline ends a connect on the exact millisecond across the wrap|s/>= (int32_t)e->timeout_ms/> (int32_t)e->timeout_ms/"
  "an interface epoch change ends old connects and connections once|s/if (live(e) \&\& e->identity.interface_epoch != interface_epoch)/if (e->result.state == ZN_TCP_CONNECT_CONNECTING \&\& e->identity.interface_epoch != interface_epoch)/"
  "immediate errors return at once and leave nothing allocated|/^        if (tcp_close(pcb) != ERR_OK)\$/,/^            tcp_abort(pcb);\$/d"
  "refused connect ends with the reset and frees the PCB|s/^    e->pcb = NULL;\$/    (void)0;/"
  "data and FIN before take stay with lwIP for the taker|s/^        return ERR_MEM;/        { pbuf_free(p); return ERR_OK; }/"
  "a VM epoch change ends live entries and frees finished ones|s/^        memset(e, 0, sizeof(\*e));\$/        (void)0;/"
  "connect completes, signals once and hands over the PCB|/^zn_status_t zn_tcp_connect_take/,/^}/{/detach(pcb);/d}"
)

mkdir -p "$work"
mapfile -t srcs < <(find "$lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                    find "$lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort)
test "${#srcs[@]}" -gt 15

common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation
        -I "$opts" -I "$net" -I "$lwip/src/include"
        -Wl,--wrap=mem_malloc,--wrap=mem_free,--wrap=memp_malloc,--wrap=memp_free)

build() { # name, tcp_connect.c, extra flags...
  local name=$1 src=$2; shift 2
  "$cc" "${common[@]}" "$@" -o "$work/$name" "$here/test_tcp_connect.c" "$src" \
    "$net/queue.c" "${srcs[@]}"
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

build sanitized "$net/tcp_connect.c" -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
run sanitized ASAN_OPTIONS=detect_leaks=1
build plain "$net/tcp_connect.c" -O2
run plain

for m in $(seq 1 "${#mutants[@]}"); do
  expect=${mutants[m-1]%%|*}
  edit=${mutants[m-1]#*|}
  dir="$work/mutant$m-src"
  mkdir -p "$dir"
  sed "$edit" "$net/tcp_connect.c" > "$dir/tcp_connect.c"
  if cmp -s "$net/tcp_connect.c" "$dir/tcp_connect.c"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m" "$dir/tcp_connect.c" -Wno-unused-variable -Wno-unused-function \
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
       -c "$net/tcp_connect.c" -o "$work/tcp_connect.arm.o"; then
    echo "ok   arm compile ($(arm-none-eabi-size -B "$work/tcp_connect.arm.o" | awk 'NR==2 {print "tcp_connect text " $1 " data " $2 " bss " $3}'))"
  else
    echo "FAIL arm compile"; status=1
  fi
fi

if [ "$status" -eq 0 ]; then
  echo "tcp connect host tests: ok"
fi
exit "$status"
