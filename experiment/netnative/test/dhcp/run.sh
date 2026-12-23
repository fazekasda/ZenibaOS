#!/usr/bin/env bash
# N50: build and run the AP-only DHCP server host harness.
#
# usage: run.sh <pinned micropython> <pinned lwIP> <n50 patch> <work directory> [pinned pico-sdk]
#
# Copies shared/netutils/dhcpserver.c and .h out of the pinned MicroPython
# twice: once unchanged (stock) and once with the N50 patch applied. Checks
# that the patched tree still has exactly one DHCP server, the one the RP2
# CMakeLists.txt builds, and that it prints nothing. Builds harness.c with
# the patched server and the unmodified lwIP core, once with AddressSanitizer
# and UndefinedBehaviorSanitizer and once optimised without them, and runs
# both, then once more with IPv6 on (dual stack, as in the RP2 port). Builds diff.c with each server and compares the transcripts. Then
# plants one defect per mutant in the patched server and requires the named
# case to fail each one, on the dual stack build. With ARM_CC and the pico-sdk
# set, also compiles the patched server for the Cortex-M33 with the soft-float
# ABI against the pico-sdk boot timer, IPv4 only and dual stack. Writes only below the work
# directory.
set -euo pipefail

mpy=$1
lwip=$2
patchfile=$3
work=$4
pico=${5:-}
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}

mkdir -p "$work"
status=0

for tree in stock patched; do
  mkdir -p "$work/$tree/shared/netutils"
  cp "$mpy/shared/netutils/dhcpserver.c" "$mpy/shared/netutils/dhcpserver.h" \
    "$work/$tree/shared/netutils/"
  chmod u+w "$work/$tree/shared/netutils/"*
done
if (cd "$work/patched" && patch -s -p1 --no-backup-if-mismatch < "$patchfile"); then
  echo "ok   patch applies to the pinned MicroPython"
else
  echo "FAIL patch does not apply"; exit 1
fi
server=$work/patched/shared/netutils/dhcpserver.c

# One server: the patch changes the stock file in place, the RP2 port builds
# that file once, and no other source in the pinned tree defines the entry
# points the CYW43 driver calls.
defs=$(grep -rl --include='*.c' -E '^void dhcp_server_(init|deinit)\(' "$mpy" | sort)
listed=$(grep -c 'shared/netutils/dhcpserver.c' "$mpy/ports/rp2/CMakeLists.txt")
if [ "$defs" = "$mpy/shared/netutils/dhcpserver.c" ] && [ "$listed" -eq 1 ] \
   && [ "$(grep -c '^void dhcp_server_init(' "$server")" -eq 1 ]; then
  echo "ok   one server (shared/netutils/dhcpserver.c, built once by ports/rp2)"
else
  echo "FAIL duplicate or missing server: $defs, listed $listed"; status=1
fi
if grep -nE '\b(printf|puts|fprintf|mp_printf)\b' "$server"; then
  echo "FAIL the patched server prints"; status=1
else
  echo "ok   the patched server prints nothing"
fi

mapfile -t srcs < <(find "$lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                    find "$lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort)
test "${#srcs[@]}" -gt 15
mapfile -t srcs6 < <(find "$lwip/src/core/ipv6" -maxdepth 1 -name '*.c' | sort)
test "${#srcs6[@]}" -gt 5

includes=(-I "$here/include" -I "$here" -I "$lwip/src/include")
common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation "${includes[@]}")
# The server's output calls are renamed so the harness counts them. The stock
# header takes bool from the MicroPython headers, which the harness leaves out.
# _FORTIFY_SOURCE would turn printf into an inline wrapper and undo the rename.
# The server clock is the harness clock.
server_flags=(-U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=0 -include stdbool.h -DMICROPY_PY_LWIP=1 -Dprintf=harness_printf -Dputs=harness_puts
              -Dfprintf=harness_fprintf "-DDHCPS_TICKS_MS64()=harness_ticks_ms64()")

build() { # name, main, tree, extra flags...
  local name=$1 main=$2 tree=$3; shift 3
  local lwip_srcs=("${srcs[@]}")
  if [[ " $* " == *" -DHARNESS_IPV6=1 "* ]]; then
    lwip_srcs+=("${srcs6[@]}")
  fi
  mkdir -p "$work/obj-$name"
  "$cc" "${common[@]}" -I "$tree" "${server_flags[@]}" "$@" \
    -c -o "$work/obj-$name/server.o" "$tree/shared/netutils/dhcpserver.c"
  "$cc" "${common[@]}" -I "$tree" "$@" -o "$work/$name" "$here/$main" "$here/wire.c" \
    "$work/obj-$name/server.o" "${lwip_srcs[@]}"
}

build sanitized harness.c "$work/patched" -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
if ASAN_OPTIONS=detect_leaks=1 "$work/sanitized"; then
  echo "ok   build sanitized (status 0)"
else
  echo "FAIL build sanitized"; status=1
fi

build plain harness.c "$work/patched" -O2
if "$work/plain" > "$work/plain.log" 2>&1 && grep -qx 'dhcp host tests: ok' "$work/plain.log"; then
  echo "ok   build plain (status 0)"
else
  cat "$work/plain.log"; echo "FAIL build plain"; status=1
fi

build dual harness.c "$work/patched" -DHARNESS_IPV6=1 -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
if ASAN_OPTIONS=detect_leaks=1 "$work/dual" > "$work/dual.log" 2>&1 \
   && grep -qx 'dhcp host tests: ok' "$work/dual.log" && grep -q 'ip stack: dual' "$work/dual.log"; then
  echo "ok   build dual stack sanitized (status 0)"
else
  cat "$work/dual.log"; echo "FAIL build dual stack"; status=1
fi

# Differential against the stock server.
build diff-stock diff.c "$work/stock" -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all
build diff-patched diff.c "$work/patched" -O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all
"$work/diff-stock" 200 200 > "$work/diff-stock.log"
"$work/diff-patched" 200 200 | sed -E 's/ 6 0$/ none/' > "$work/diff-patched.log"
steps=$(grep -vc '^seed' "$work/diff-stock.log" || true)
naks=$("$work/diff-patched" 200 200 | grep -c ' 6 0$' || true)
acks=$(grep -c ' 5 ' "$work/diff-stock.log" || true)
if [ "$steps" -gt 10000 ] && [ "$acks" -gt 1000 ] && cmp -s "$work/diff-stock.log" "$work/diff-patched.log"; then
  echo "ok   differential: 200 seeds, $steps replies equal, $acks ACKs, $naks NAKs where stock is silent"
else
  diff "$work/diff-stock.log" "$work/diff-patched.log" | head -20
  echo "FAIL differential ($steps steps, $acks ACKs)"; status=1
fi

# The Arm compile takes DHCPS_TICKS_MS64 from the pinned pico-sdk boot timer,
# the default on the device. include-pico stands in for its generated headers.
if [ -n "${ARM_CC:-}" ]; then
  if [ -z "$pico" ]; then
    echo "FAIL build arm: no pico-sdk given"; status=1
  else
    pico_inc=()
    while read -r d; do pico_inc+=(-I "$d"); done < <(find "$pico/src/common" "$pico/src/rp2_common" \
      "$pico/src/rp2350" -type d -name include -not -path '*host*' -not -path '*riscv*' | sort)
    for stack in 0 1; do
      if "$ARM_CC" -std=gnu11 -Wall -Wextra -Werror -Os -mcpu=cortex-m33 -mthumb \
           -mfloat-abi=soft -DMICROPY_PY_LWIP=1 -DHARNESS_IPV6=$stack -DPICO_RP2350=1 \
           -DPICO_ON_DEVICE=1 -DPICO_CONFIG_HEADER=empty_config.h -I "$here/include" \
           -I "$work/patched" -I "$lwip/src/include" -I "$here/include-pico" "${pico_inc[@]}" \
           -c -o "$work/dhcpserver-arm$stack.o" "$server" \
         && "${ARM_CC%gcc}nm" "$work/dhcpserver-arm$stack.o" | grep -q ' U time_us_64$'; then
        echo "ok   build arm (cortex-m33, soft-float, LWIP_IPV6 $stack, pico-sdk clock)"
      else
        echo "FAIL build arm (LWIP_IPV6 $stack)"; status=1
      fi
    done
  fi
fi

# Each mutant: the first case that must catch it, the text it replaces and the
# replacement, separated by @@. sed -z lets a pattern span lines; the sed
# delimiter is #. In patterns, | is literal and [ is escaped; in
# replacements, & is escaped.
mutants=(
  "bind@@    udp_bind_netif(udp, netif);\n@@"
  "bind failure@@        udp_remove(udp);\n        d->status = -MP_EADDRINUSE;@@        d->status = -MP_EADDRINUSE;"
  "bind failure@@ || (sip - base) < DHCPS_MAX_IP@@"
  "bind@@    d->send_dns = false;\n\n@@    d->send_dns = true;\n\n"
  "bind@@    d->send_router = false;\n    d->send_dns = false;\n\n@@    d->send_router = true;\n    d->send_dns = false;\n\n"
  "option selection@@    if (reply_type != DHCPNACK) {@@    if (1) {"
  "option selection@@    memset(dhcp_msg.sname, 0, sizeof(dhcp_msg.sname));@@"
  "option selection@@                want = get_be32(dhcp_msg.ciaddr);@@                want = 0;"
  "option selection@@                reply_type = DHCPNACK;@@                return;"
  "lease reuse@@            if (never == DHCPS_MAX_IP && mac_is_zero(l->mac)) {@@            if (never == DHCPS_MAX_IP) {"
  "long idle@@    return l->state != DHCPS_LEASE_FREE && l->expiry > now;@@    return l->state != DHCPS_LEASE_FREE \&\& (int32_t)(uint32_t)(l->expiry - now) > 0;"
  "long idle@@    uint64_t now = DHCPS_TICKS_MS64();@@    uint64_t now = (uint32_t)DHCPS_TICKS_MS64();"
  "dual stack@@    ip_addr_copy_from_ip4(d->ip, \*ip_2_ip4(ip));@@    ip_addr_copy(d->ip, *ip);"
  "bind@@    if (mask == 0 @@    if (!IP_IS_V4(ip) || mask == 0 "
  "lease reuse@@                l->expiry = now + DHCPS_OFFER_MS;@@                l->expiry = now + DHCPS_LEASE_MS;"
  "lease reuse@@            if (l->state != DHCPS_LEASE_BOUND) {@@            if (l->state == DHCPS_LEASE_FREE) {"
  "lease reuse@@                    if (i != yi && memcmp@@                    if (0 \&\& memcmp"
  "lease reuse@@                memset(&d->lease\[i\], 0, sizeof(d->lease\[i\]));\n            }\n            return;@@            }\n            return;"
  "lease of a gone client@@        if (!listed(l->mac, macs, n) && (oldest@@        if ((oldest"
  "lease of a gone client@@l->expiry < oldest->expiry@@l->expiry > oldest->expiry"
  "lease of a gone client@@ || !listed(mac, macs, n)) {@@) {"
  "lease of a gone client@@    memset(d->waiting, 0, sizeof(d->waiting));\n    d->send_router@@    d->send_router"
  "identifier redaction@@    if (len < DHCP_MIN_SIZE@@    printf(\"%u\", (unsigned)len);\n    if (len < DHCP_MIN_SIZE"
  "lease of a gone client@@    memset(d->lease, 0, sizeof(d->lease));\n    memset(d->waiting, 0, sizeof(d->waiting));\n    d->send_router = false;\n    d->send_dns = false;\n    d->status = -MP_ENODEV;@@    d->send_router = false;\n    d->send_dns = false;\n    d->status = -MP_ENODEV;"
  "bind@@        udp_remove(d->udp);\n        d->udp = NULL;@@        d->udp = NULL;"
  "deinit@@    return d->udp != NULL ? 0 : d->status != 0 ? d->status : -MP_ENODEV;@@    return d->udp != NULL ? 0 : d->status;"
  "malformed input@@        || dhcp_msg.op != BOOTREQUEST\n@@\n"
  "malformed input@@        || (dhcp_msg.chaddr\[0\] & 1) != 0) {@@        ) {"
  "malformed input@@            i++;\n            continue;@@            i += 2 + opt\[i + 1\];\n            continue;"
  "malformed input@@    if (o == NULL || o\[1\] != 1) {@@    if (o == NULL) {"
)

m=0
for row in "${mutants[@]}"; do
  m=$((m + 1))
  expect=${row%%@@*}
  rest=${row#*@@}
  from=${rest%%@@*}
  to=${rest#*@@}
  mkdir -p "$work/mutant$m/shared/netutils"
  cp "$work/patched/shared/netutils/dhcpserver.h" "$work/mutant$m/shared/netutils/"
  sed -z "s#$from#$to#" "$server" > "$work/mutant$m/shared/netutils/dhcpserver.c"
  if cmp -s "$server" "$work/mutant$m/shared/netutils/dhcpserver.c"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m/run" harness.c "$work/mutant$m" -DHARNESS_IPV6=1 -O1 -g -fsanitize=address,undefined \
    -fno-sanitize-recover=all -Wno-unused-variable -Wno-unused-but-set-variable \
    -Wno-unused-value -Wno-unused-function
  if ASAN_OPTIONS=detect_leaks=1 "$work/mutant$m/run" > "$work/mutant$m.log" 2>&1; then
    cat "$work/mutant$m.log"
    echo "FAIL mutant $m was not caught"; status=1
  else
    caught=$(grep -m1 "^FAIL " "$work/mutant$m.log" || true)
    # A sanitizer abort counts when it happened in the expected case.
    if [ -z "$caught" ] && grep -q "ERROR: AddressSanitizer\|runtime error:" "$work/mutant$m.log"; then
      last=$(grep "^--   " "$work/mutant$m.log" | tail -n 1 || true)
      caught="FAIL ${last#--   }: sanitizer"
    fi
    if [[ "$caught" == "FAIL $expect:"* ]]; then
      echo "ok   mutant $m caught by: $expect"
    else
      tail -5 "$work/mutant$m.log"
      echo "FAIL mutant $m failed elsewhere: ${caught:-no FAIL line}"; status=1
    fi
  fi
done

if [ "$status" -eq 0 ]; then
  echo "dhcp harness: ok"
fi
exit "$status"
