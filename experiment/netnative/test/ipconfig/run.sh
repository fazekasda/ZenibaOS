#!/usr/bin/env bash
# N48: build and run the station IPv4 addressing host harness.
#
# usage: run.sh <firmware/net> <pinned cyw43-driver> <pinned lwIP> \
#               <lwip-dns-flush.patch> <work directory>
#
# Copies the pinned lwIP tree and applies the N23 flush patch. Builds
# harness.c with firmware/net/ipconfig.c, station.c and resolver.c unchanged
# and the patched lwIP core twice, once with AddressSanitizer and
# UndefinedBehaviorSanitizer and once optimised without them, and runs both.
# The station harness's include directory supplies lwipopts.h and the CYW43
# port settings. Then plants one defect per mutant in a copy of ipconfig.c or
# station.c and requires the named case to fail each one. With ARM_CC set,
# also compiles ipconfig.c for the Cortex-M33 with the soft-float ABI.
# Writes only below the work directory.
set -euo pipefail

net=$1
cyw43=$2
lwip=$3
patchfile=$4
work=$5
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}

mkdir -p "$work"
rm -rf "$work/lwip"
cp -r "$lwip" "$work/lwip"
chmod -R u+w "$work/lwip"
patch -s -d "$work/lwip" -p1 < "$patchfile"
grep -q '^dns_flush_all(void)$' "$work/lwip/src/core/dns.c"

mapfile -t srcs < <(find "$work/lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                    find "$work/lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort)
test "${#srcs[@]}" -gt 15

includes=(-I "$here/../station/include" -I "$net" -I "$cyw43/src" -I "$work/lwip/src/include")
common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation "${includes[@]}")

build() { # name, ipconfig.c, station.c, extra flags...
  local name=$1 ipconfig=$2 station=$3; shift 3
  "$cc" "${common[@]}" "$@" -o "$work/$name" "$here/harness.c" "$ipconfig" "$station" \
    "$net/resolver.c" "${srcs[@]}"
}

status=0
build sanitized "$net/ipconfig.c" "$net/station.c" -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
if ASAN_OPTIONS=detect_leaks=1 "$work/sanitized"; then
  echo "ok   build sanitized (status 0)"
else
  echo "FAIL build sanitized"; status=1
fi

build plain "$net/ipconfig.c" "$net/station.c" -O2
if "$work/plain" > "$work/plain.log" 2>&1; then
  echo "ok   build plain (status 0)"
else
  cat "$work/plain.log"; echo "FAIL build plain"; status=1
fi

if [ -n "${ARM_CC:-}" ]; then
  if "$ARM_CC" -std=gnu11 -Wall -Wextra -Werror -Os -mcpu=cortex-m33 -mthumb \
       -mfloat-abi=soft "${includes[@]}" -c -o "$work/ipconfig-arm.o" "$net/ipconfig.c"; then
    echo "ok   build arm (cortex-m33, soft-float)"
  else
    echo "FAIL build arm"; status=1
  fi
fi

# Each mutant: the file, the first case that must catch it, the text it
# replaces and the replacement. sed -z lets a pattern span lines.
mutants=(
  "ipconfig.c|check rules|gateway == address) {|0) {"
  "ipconfig.c|check rules|!unicast(address) \\|\\| !host_of(address, mask)|!unicast(address)"
  "ipconfig.c|check rules|#define ZN_IPCONFIG_PREFIX_MAX 30u|#define ZN_IPCONFIG_PREFIX_MAX 31u"
  "ipconfig.c|check rules|if (((dns ^ address) \\& mask) == 0 \\&\\& !host_of(dns, mask)) {|if (0) {"
  "ipconfig.c|dhcp to static|    dhcp_release_and_stop(n);\\n    netif_set_addr|    netif_set_addr"
  "ipconfig.c|dhcp to static|        dns_setserver(i, NULL);|        (void)i;"
  "ipconfig.c|same name stale DNS|    st->static_netmask = mask;\\n    st->renumbered = true;|    st->static_netmask = mask;"
  "ipconfig.c|static to dhcp|        netif_set_addr(n, IP4_ADDR_ANY4, IP4_ADDR_ANY4, IP4_ADDR_ANY4);|"
  "ipconfig.c|static to dhcp|        err_t err = dhcp_start(n);|        err_t err = ERR_OK;"
  "ipconfig.c|dhcp start fault and retry|        if (err != ERR_OK) {|        if (0) {"
  "ipconfig.c|dhcp start fault and retry|(!active \\|\\| dhcp_running_locked(n))|1"
  "ipconfig.c|invalid before disruption|if (zn_ipconfig_check(cfg) != ZN_IPCONFIG_OK) {|if (zn_ipconfig_check(cfg) == ZN_IPCONFIG_MISSING) {"
  "station.c|static before join|        zn_ipconfig_apply_locked(st);|"
  "station.c|leave and rejoin keep static|if (STA_ACTIVE(cyw) \\&\\& st->static_address == 0) {|if (STA_ACTIVE(cyw)) {"
  "station.c|no stale up|fresh = !dhcp_running \\&\\& address == st->static_address;|fresh = true;"
)

m=0
for row in "${mutants[@]}"; do
  m=$((m + 1))
  IFS='|' read -r file expect from to <<< "$row"
  mkdir -p "$work/mutant$m"
  cp "$net/ipconfig.c" "$net/station.c" "$work/mutant$m/"
  chmod u+w "$work/mutant$m"/*.c
  # The prefix limit lives in ipconfig.h: a mutant copy of it shadows the original.
  if [[ "$from" == "#define"* ]]; then
    sed -z "s|$from|$to|" "$net/ipconfig.h" > "$work/mutant$m/ipconfig.h"
    target=ipconfig.h
    src=$net/ipconfig.h
  else
    sed -z "s|$from|$to|" "$net/$file" > "$work/mutant$m/$file"
    target=$file
    src=$net/$file
  fi
  if cmp -s "$src" "$work/mutant$m/$target"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m/run" "$work/mutant$m/ipconfig.c" "$work/mutant$m/station.c" -O1 \
    -I "$work/mutant$m" -Wno-unused-variable -Wno-unused-but-set-variable \
    -Wno-unused-value -Wno-unused-function
  if "$work/mutant$m/run" > "$work/mutant$m.log" 2>&1; then
    cat "$work/mutant$m.log"
    echo "FAIL mutant $m was not caught"; status=1
  else
    caught=$(grep -m1 "^FAIL " "$work/mutant$m.log" || true)
    if [[ "$caught" == "FAIL $expect:"* ]]; then
      echo "ok   mutant $m caught by: $expect"
    else
      cat "$work/mutant$m.log"
      echo "FAIL mutant $m failed elsewhere: $caught"; status=1
    fi
  fi
done

if [ "$status" -eq 0 ]; then
  echo "ipconfig harness: ok"
fi
exit "$status"
