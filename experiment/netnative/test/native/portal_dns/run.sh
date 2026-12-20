#!/usr/bin/env bash
# N77: build and run the AP-only portal DNS responder host tests.
#
# usage: run.sh <firmware/net> <pinned lwIP source tree> <lwipopts directory> <work directory>
#
# Builds test_portal_dns.c with firmware/net/portal_dns.c, firmware/net/udp.c
# and the unmodified lwIP core twice, with AddressSanitizer and
# UndefinedBehaviorSanitizer and optimised without them, and runs both. The
# lwIP options are the N07 harness's (experiment/netnative/test/lwip/include).
# Then plants each mutant below into a copy of portal_dns.c and requires the
# named case to fail it. Last, compiles portal_dns.c for the Cortex-M33 if
# arm-none-eabi-gcc is on PATH. Writes only below the work directory.
set -euo pipefail

net=$1
lwip=$2
opts=$3
work=$4
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}

# Each mutant: the case that must catch it, then a sed expression on
# portal_dns.c.
mutants=(
  "A queries for any name get one answer with the AP address|s/memcpy(a + 12, \&d->address, 4);/memcpy(a + 12, \&meta->address, 4);/"
  "A queries for any name get one answer with the AP address|s/put32(a + 6, ZN_PORTAL_DNS_TTL);/put32(a + 6, 3600u);/"
  "A queries for any name get one answer with the AP address|s/put16(a, 0xc00cu);/put16(a, 0xc00eu);/"
  "A queries for any name get one answer with the AP address|s/zn_udp_send(d->udp, \&d->identity, meta->address, meta->port,/zn_udp_send(d->udp, \&d->identity, meta->address, 53,/"
  "A queries for any name get one answer with the AP address|s/memcpy(response + DNS_HEADER_SIZE, msg + DNS_HEADER_SIZE, qlen);/memset(response + DNS_HEADER_SIZE, 0, qlen);/"
  "A queries for any name get one answer with the AP address|s/zn_udp_open(d->udp, identity, identity->interface_epoch, ZN_PORTAL_DNS_PORT, 0)/zn_udp_open(d->udp, identity, identity->interface_epoch, 5353, 0)/"
  "AAAA, MX, ANY and a non-IN class get NOERROR with no answer|s/answer ? 1 : 0)/1)/"
  "AAAA, MX, ANY and a non-IN class get NOERROR with no answer|s/int answer = qtype == DNS_TYPE_A \&\& qclass == DNS_CLASS_IN;/int answer = qtype == DNS_TYPE_A;/"
  "a non-QUERY opcode gets NOTIMP and no question|s/if (opcode != 0) {/if (0) {/"
  "a datagram with QR set is dropped, not answered|s/if ((flags \& DNS_FLAG_QR) != 0) {/if (0) {/"
  "malformed headers and truncated questions get FORMERR|s/get16(msg + 4) != 1u/get16(msg + 4) == 0u/"
  "malformed headers and truncated questions get FORMERR|s/if (get16(msg + 4) != 1u || get16(msg + 6) != 0u || get16(msg + 8) != 0u) {/if (get16(msg + 4) != 1u || get16(msg + 8) != 0u) {/"
  "compression pointers and reserved label types are refused unfollowed|s/if ((label \& 0xc0u) != 0)/if (0)/"
  "compression pointers and reserved label types are refused unfollowed|s/if ((label \& 0xc0u) != 0)/if ((label \& 0xc0u) == 0xc0u)/"
  "a 255-octet name is answered in 287 bytes; a longer one is FORMERR|s/if (pos + 1u - DNS_HEADER_SIZE > 255u)/if (pos + 1u - DNS_HEADER_SIZE > 65000u)/"
  "queries over 512 bytes are dropped and 512 is the boundary|s/meta->truncated || meta->size > ZN_PORTAL_DNS_MESSAGE_MAX ||/0 ||/"
  "enable refuses without an up AP netif and leaves no listener|s/if (ap == NULL) {/if (0) {/"
  "the listener is bound to the AP netif only|s/udp_bind_netif(pcb, ap);/(void)pcb;/"
  "disable drops queued queries and releases the endpoint|s/zn_status_t rc = zn_udp_close(d->udp, \&d->identity);/zn_status_t rc = ZN_STATUS_OK;/"
  "disable is idempotent and the DHCP hook follows the listener|s/if (d == NULL || !d->enabled)/if (d == NULL || d->address == 0)/"
  "enable needs an active AP and the current interface epoch|s/if (!ap_active) {/if (0) {/"
  "enable needs an active AP and the current interface epoch|s/if (identity->interface_epoch != interface_epoch) {/if (0) {/"
  "EDNS ARCOUNT is accepted and ignored, response ARCOUNT is zero|s/if (get16(msg + 4) != 1u || get16(msg + 6) != 0u || get16(msg + 8) != 0u) {/if (get16(msg + 4) != 1u || get16(msg + 6) != 0u || get16(msg + 8) != 0u || get16(msg + 10) != 0u) {/"
  "an interface epoch change stops the responder and frees its entry|s/if (rc == ZN_STATUS_CANCELLED || rc == ZN_STATUS_STALE) {/if (0) {/"
  "a refused reply allocation is counted and leaks nothing|s/d->stats.send_failed++;/;/"
)

mkdir -p "$work"
mapfile -t srcs < <(find "$lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                    find "$lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort)
test "${#srcs[@]}" -gt 15

common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation
        -I "$opts" -I "$net" -I "$lwip/src/include"
        -Wl,--wrap=mem_malloc,--wrap=mem_free,--wrap=memp_malloc,--wrap=memp_free)

build() { # name, portal_dns.c, extra flags...
  local name=$1 src=$2; shift 2
  "$cc" "${common[@]}" "$@" -o "$work/$name" "$here/test_portal_dns.c" "$src" \
    "$net/udp.c" "${srcs[@]}"
}

status=0
RUN_TIMEOUT_S=${RUN_TIMEOUT_S:-300}
run() { # name, environment...
  local name=$1 rc=0; shift
  env "$@" timeout -k 5 "$RUN_TIMEOUT_S" "$work/$name" > "$work/$name.log" 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    if [ "$name" = sanitized ]; then grep -v '^note ' "$work/$name.log"; fi
    echo "ok   build $name (status 0)"
  else
    cat "$work/$name.log"
    echo "FAIL build $name (exit $rc)"; status=1
  fi
}

build sanitized "$net/portal_dns.c" -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
run sanitized ASAN_OPTIONS=detect_leaks=1
build plain "$net/portal_dns.c" -O2
run plain

for m in $(seq 1 "${#mutants[@]}"); do
  expect=${mutants[m-1]%%|*}
  edit=${mutants[m-1]#*|}
  dir="$work/mutant$m-src"
  mkdir -p "$dir"
  sed "$edit" "$net/portal_dns.c" > "$dir/portal_dns.c"
  if cmp -s "$net/portal_dns.c" "$dir/portal_dns.c"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m" "$dir/portal_dns.c" -Wno-unused-variable -Wno-unused-function \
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
       -c "$net/portal_dns.c" -o "$work/portal_dns.arm.o"; then
    echo "ok   arm compile ($(arm-none-eabi-size -B "$work/portal_dns.arm.o" | awk 'NR==2 {print "portal_dns text " $1 " data " $2 " bss " $3}'))"
  else
    echo "FAIL arm compile"; status=1
  fi
fi

if [ "$status" -eq 0 ]; then
  echo "portal dns host tests: ok"
fi
exit "$status"
