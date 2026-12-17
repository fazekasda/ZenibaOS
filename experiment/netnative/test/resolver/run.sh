#!/usr/bin/env bash
# N23: build and run the resolver host harness.
#
# usage: run.sh <firmware/net> <pinned lwIP> <lwip-dns-flush.patch> <work directory>
#
# Copies the pinned lwIP tree and applies the flush patch. Builds harness.c
# with firmware/net/resolver.c unchanged and the patched lwIP core twice,
# once with AddressSanitizer and UndefinedBehaviorSanitizer and once
# optimised without them, and runs both. Builds the control harness against
# the unpatched lwIP, where the epoch cases must show the stale answers the
# patch removes. Then plants one defect per mutant, in resolver.c or in the
# patched dns.c, and requires the named case to fail each one. With ARM_CC
# set, also compiles resolver.c for the Cortex-M33 with the soft-float ABI.
# Writes only below the work directory.
set -euo pipefail

net=$1
lwip=$2
patchfile=$3
work=$4
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}

mkdir -p "$work"
rm -rf "$work/lwip"
cp -r "$lwip" "$work/lwip"
chmod -R u+w "$work/lwip"
patch -s -d "$work/lwip" -p1 < "$patchfile"
grep -q '^dns_flush_all(void)$' "$work/lwip/src/core/dns.c"

sources() { # lwIP tree
  find "$1/src/core" -maxdepth 1 -name '*.c' | sort
  find "$1/src/core/ipv4" -maxdepth 1 -name '*.c' | sort
}
mapfile -t patched < <(sources "$work/lwip")
mapfile -t pinned < <(sources "$lwip")
test "${#patched[@]}" -gt 15

common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation -I "$here/include" -I "$net")

build() { # name, lwIP tree, resolver.c, dns.c, extra flags...
  local name=$1 tree=$2 resolver=$3 dns=$4; shift 4
  local srcs=()
  for s in $(sources "$tree"); do
    if [ "$(basename "$s")" = dns.c ]; then srcs+=("$dns"); else srcs+=("$s"); fi
  done
  "$cc" "${common[@]}" -I "$tree/src/include" "$@" -o "$work/$name" \
    "$here/harness.c" "$resolver" "${srcs[@]}"
}

status=0
build sanitized "$work/lwip" "$net/resolver.c" "$work/lwip/src/core/dns.c" \
  -O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all
if ASAN_OPTIONS=detect_leaks=1 "$work/sanitized"; then
  echo "ok   build sanitized (status 0)"
else
  echo "FAIL build sanitized"; status=1
fi

build plain "$work/lwip" "$net/resolver.c" "$work/lwip/src/core/dns.c" -O2
if "$work/plain" > "$work/plain.log" 2>&1; then
  echo "ok   build plain (status 0)"
else
  cat "$work/plain.log"; echo "FAIL build plain"; status=1
fi

# The control build declares dns_flush_all itself, as a no-op.
build control "$lwip" "$net/resolver.c" "$lwip/src/core/dns.c" -O1 -DCONTROL \
  -include "$here/include/control.h"
if "$work/control" > "$work/control.log" 2>&1 &&
   grep -qx 'resolver control: stale paths shown' "$work/control.log"; then
  sed 's/^ok   /ok   control: /' "$work/control.log" | grep '^ok   control: '
  echo "ok   build control (unpatched lwIP shows both stale paths)"
else
  cat "$work/control.log"; echo "FAIL build control"; status=1
fi

if [ -n "${ARM_CC:-}" ]; then
  if "$ARM_CC" -std=gnu11 -Wall -Wextra -Werror -Os -mcpu=cortex-m33 -mthumb \
       -mfloat-abi=soft -I "$here/include" -I "$net" -I "$work/lwip/src/include" \
       -c -o "$work/resolver-arm.o" "$net/resolver.c"; then
    echo "ok   build arm (cortex-m33, soft-float)"
  else
    echo "FAIL build arm"; status=1
  fi
fi

# Each mutant: the file (resolver or dns), the first case that must catch it,
# the text it replaces and the replacement. sed -z lets a pattern span lines.
mutants=(
  "resolver|invalid names and stale epoch|if (identity->interface_epoch != r->epoch) {|if (0) {"
  "resolver|epoch: old cache|    dns_flush_all();\\n|"
  "resolver|reused entry|if (e->state != PENDING \\|\\| e->seq != (uint16_t)(token >> 8)) {|if (e->state != PENDING) {"
  "resolver|epoch: in-flight same name|        if (was_pending) {\\n            r->stats.cancelled++;|        if (0) {\\n            r->stats.cancelled++;"
  "resolver|epoch: unread answer|        e->state = ENDED;|        if (was_pending) e->state = ENDED;"
  "resolver|cancelled then late|        e->state = FREE;\\n        rc = ZN_STATUS_OK;|        rc = ZN_STATUS_OK;"
  "resolver|numeric|if (ip4addr_aton(host, \\&numeric)) {|if (0) {"
  "resolver|delayed and cached|        e->state = FREE;\\n    }\\n    unlock(r);|    }\\n    unlock(r);"
  "dns|epoch: release|      dns_call_found(i, NULL);\\n    }\\n    dns_table\\[i\\].state = DNS_STATE_UNUSED;|    }\\n    dns_table[i].state = DNS_STATE_UNUSED;"
)

m=0
for row in "${mutants[@]}"; do
  m=$((m + 1))
  IFS='|' read -r file expect from to <<< "$row"
  mkdir -p "$work/mutant$m"
  resolver=$net/resolver.c
  dns=$work/lwip/src/core/dns.c
  if [ "$file" = resolver ]; then
    original=$resolver; resolver=$work/mutant$m/resolver.c; target=$resolver
  else
    original=$dns; dns=$work/mutant$m/dns.c; target=$dns
  fi
  sed -z "s|$from|$to|" "$original" > "$target"
  if cmp -s "$original" "$target"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m/run" "$work/lwip" "$resolver" "$dns" -O1 -Wno-unused-variable \
    -Wno-unused-but-set-variable -Wno-unused-value -Wno-unused-function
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
  echo "resolver harness: ok"
fi
exit "$status"
