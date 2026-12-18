#!/usr/bin/env bash
# N53: build and run the multicast host tests.
#
# usage: run.sh <firmware/net> <pinned lwIP source tree> <lwipopts directory> <work directory>
#
# Builds test_multicast.c with firmware/net/multicast.c, firmware/net/udp.c,
# the unmodified lwIP core with IGMP and the lwIP mDNS responder twice, with
# AddressSanitizer and UndefinedBehaviorSanitizer and optimised without
# them, and runs both. The lwIP options are this directory's include/,
# which adds IGMP and mDNS to the N07 options (the lwipopts directory
# argument). Then plants each mutant below into a copy of multicast.c or
# udp.c and requires the named case to fail it. Last, compiles both files
# for the Cortex-M33 if arm-none-eabi-gcc is on PATH. Writes only below the
# work directory.
set -euo pipefail

net=$1
lwip=$2
opts=$3
work=$4
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}

# Each mutant: the file, the case that must catch it, then a sed expression.
# Removing the group, all-systems or IGMP-flag checks of zn_mcast_join is not
# among them: lwIP refuses the same joins with ERR_VAL, which also maps to
# INVALID, so those mutants change no result.
mutants=(
  "multicast.c|owners share one lwIP join per group and netif|s/    if (gi < 0) {/    gi = -1; if (gi < 0) {/"
  "multicast.c|owners share one lwIP join per group and netif|s/    if (--g->refs == 0)/    if (--g->refs != 0xffff)/"
  "multicast.c|owners share one lwIP join per group and netif|s/            t->stats.leaves++;/            ;/"
  "udp.c|an opted-in N27 endpoint receives a joined group|s/    e->flags |= ZN_UDP_MULTICAST;//"
  "udp.c|multicast sends use the endpoint TTL and netif|s/    if (ttl > 0xffu || /    if (/"
  "multicast.c|joins refuse bad groups, netifs and duplicates|s/    if (find_member(t, id, netif_index, group) >= 0)/    if (0)/"
  "multicast.c|full tables and lwIP memory refuse with nothing left|s/            return ZN_STATUS_NO_SPACE;\$/            gi = 0;/"
  "multicast.c|only the full identity names a membership|s/a->slot == b->slot \&\& //"
  "multicast.c|owner stop and VM reset leave only that owner's groups|s/if (m->used \&\& m->owner.vm_epoch != vm_epoch)/if (m->used)/"
  "multicast.c|an address change leaves the old epoch's groups|s/            g->interface_epoch == interface_epoch)/            1)/"
  "multicast.c|an address change leaves the old epoch's groups|s/if (g->group == 0 || g->interface_epoch == interface_epoch)/if (g->group == 0)/"
  "multicast.c|a removed netif is not called at leave|s/        t->stats.leave_skipped++;//"
  "multicast.c|joins refuse bad groups, netifs and duplicates|s/    if (id->interface_epoch != interface_epoch)/    if (0)/"
  "udp.c|an opted-in N27 endpoint receives a joined group|s/(is_multicast(dest) \&\& !(e->flags \& ZN_UDP_MULTICAST))/is_multicast(dest)/"
  "udp.c|an opted-in N27 endpoint receives a joined group|s/(is_multicast(dest) \&\& !(e->flags \& ZN_UDP_MULTICAST))/0/"
  "udp.c|multicast sends use the endpoint TTL and netif|s/    udp_set_multicast_ttl(e->pcb, (u8_t)ttl);//"
  "udp.c|multicast sends use the endpoint TTL and netif|s/    udp_set_multicast_netif_index(e->pcb, (u8_t)netif_index);//"
  "udp.c|multicast sends use the endpoint TTL and netif|s/!destination_ok(e, address, port) || is_multicast(address)/!destination_ok(e, address, port)/"
  "udp.c|multicast sends use the endpoint TTL and netif|s/(is_multicast(address) \&\& !(e->flags \& ZN_UDP_MULTICAST))/0/"
)

mkdir -p "$work"
mapfile -t srcs < <(find "$lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                    find "$lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort;
                    find "$lwip/src/apps/mdns" -maxdepth 1 -name '*.c' | sort)
test "${#srcs[@]}" -gt 18

common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation
        -I "$here/include" -I "$opts" -I "$net" -I "$lwip/src/include"
        -Wl,--wrap=mem_malloc,--wrap=mem_calloc,--wrap=mem_free,--wrap=memp_malloc,--wrap=memp_free)

build() { # name, multicast.c, udp.c, extra flags...
  local name=$1 mc=$2 udp=$3; shift 3
  "$cc" "${common[@]}" "$@" -o "$work/$name" "$here/test_multicast.c" "$mc" "$udp" "${srcs[@]}"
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

build sanitized "$net/multicast.c" "$net/udp.c" -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
run sanitized ASAN_OPTIONS=detect_leaks=1
build plain "$net/multicast.c" "$net/udp.c" -O2
run plain

for m in $(seq 1 "${#mutants[@]}"); do
  entry=${mutants[m-1]}
  file=${entry%%|*}; entry=${entry#*|}
  expect=${entry%%|*}
  edit=${entry#*|}
  dir="$work/mutant$m-src"
  mkdir -p "$dir"
  cp --no-preserve=mode "$net/multicast.c" "$net/udp.c" "$dir/"
  sed "$edit" "$net/$file" > "$dir/$file"
  if cmp -s "$net/$file" "$dir/$file"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m" "$dir/multicast.c" "$dir/udp.c" -Wno-unused-variable -Wno-unused-function \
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
  ok=1
  for f in multicast udp; do
    if arm-none-eabi-gcc -std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter -Wno-address \
         -mcpu=cortex-m33 -mthumb -mfloat-abi=soft -Os -I "$here/include" -I "$opts" -I "$net" \
         -I "$lwip/src/include" -c "$net/$f.c" -o "$work/$f.arm.o"; then
      echo "note arm $(arm-none-eabi-size -B "$work/$f.arm.o" | awk -v f=$f 'NR==2 {print f " text " $1 " data " $2 " bss " $3}')"
    else
      ok=0
    fi
  done
  if [ "$ok" -eq 1 ]; then echo "ok   arm compile"; else echo "FAIL arm compile"; status=1; fi
fi

if [ "$status" -eq 0 ]; then
  echo "multicast host tests: ok"
fi
exit "$status"
