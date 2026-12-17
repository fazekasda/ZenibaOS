#!/usr/bin/env bash
# N27: build and run the UDP host tests.
#
# usage: run.sh <firmware/net> <pinned lwIP source tree> <lwipopts directory> <work directory>
#
# Builds test_udp.c with firmware/net/udp.c and the
# unmodified lwIP core twice, with AddressSanitizer and
# UndefinedBehaviorSanitizer and optimised without them, and runs both. The
# lwIP options are the N07 harness's (experiment/netnative/test/lwip/include).
# Then plants each mutant below into a copy of udp.c and requires the
# named case to fail it. Last, compiles udp.c for the Cortex-M33 if
# arm-none-eabi-gcc is on PATH. Writes only below the work directory.
set -euo pipefail

net=$1
lwip=$2
opts=$3
work=$4
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}

# Each mutant: the case that must catch it, then a sed expression on udp.c.
mutants=(
  "source validation drops port 0|s/if (port == 0 || source == 0/if (source == 0/"
  "broadcast needs the opt-in|s/!(e->flags \& ZN_UDP_BROADCAST))) {/0)) {/"
  "broadcast needs the opt-in|s/if (is_broadcast(address) \&\& !(e->flags \& ZN_UDP_BROADCAST))/if (0)/"
  "truncation keeps a prefix|s/meta->truncated = n < s->size;/meta->truncated = s->length < s->size;/"
  "truncation keeps a prefix|s/if (length > ZN_UDP_DATAGRAM_MAX ||/if (length > 65000 ||/"
  "a full ring drops the newest|s/} else if (e->count == ZN_UDP_QUEUED) {/} else if (0) {/"
  "bound endpoint receives|/e->stats.received++;/{n;d}"
  "zero-length datagrams are data|/udp_sendto(e->pcb, p/{n;d}"
  "an interface epoch change ends old endpoints once|s/if (e->state == ZN_UDP_OPEN \&\& e->identity.interface_epoch != interface_epoch)/if (e->identity.interface_epoch != interface_epoch \&\& e->state != ZN_UDP_FREE)/"
  "a late callback with an old token|s/if (e->token != token || e->pcb != pcb/if (e->pcb != pcb/"
  "only the full identity names an endpoint|s/a->slot == b->slot \&\& //"
  "a VM epoch reset frees old endpoints|s/e->identity.vm_epoch != vm_epoch/e->identity.vm_epoch == vm_epoch/"
)

mkdir -p "$work"
mapfile -t srcs < <(find "$lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                    find "$lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort)
test "${#srcs[@]}" -gt 15

common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation
        -I "$opts" -I "$net" -I "$lwip/src/include"
        -Wl,--wrap=mem_malloc,--wrap=mem_free,--wrap=memp_malloc,--wrap=memp_free)

build() { # name, udp.c, extra flags...
  local name=$1 src=$2; shift 2
  "$cc" "${common[@]}" "$@" -o "$work/$name" "$here/test_udp.c" "$src" "${srcs[@]}"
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

build sanitized "$net/udp.c" -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
run sanitized ASAN_OPTIONS=detect_leaks=1
build plain "$net/udp.c" -O2
run plain

for m in $(seq 1 "${#mutants[@]}"); do
  expect=${mutants[m-1]%%|*}
  edit=${mutants[m-1]#*|}
  dir="$work/mutant$m-src"
  mkdir -p "$dir"
  sed "$edit" "$net/udp.c" > "$dir/udp.c"
  if cmp -s "$net/udp.c" "$dir/udp.c"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m" "$dir/udp.c" -Wno-unused-variable -Wno-unused-function \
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
       -c "$net/udp.c" -o "$work/udp.arm.o"; then
    echo "ok   arm compile ($(arm-none-eabi-size -B "$work/udp.arm.o" | awk 'NR==2 {print "udp text " $1 " data " $2 " bss " $3}'))"
  else
    echo "FAIL arm compile"; status=1
  fi
fi

if [ "$status" -eq 0 ]; then
  echo "udp host tests: ok"
fi
exit "$status"
