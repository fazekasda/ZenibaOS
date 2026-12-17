#!/usr/bin/env bash
# N07: build and run the raw lwIP host harness.
#
# usage: run.sh <pinned lwIP source tree> <work directory>
#
# Builds harness.c against the unmodified lwIP core twice, once with
# AddressSanitizer and UndefinedBehaviorSanitizer and once optimised
# without them, and runs both. Then builds each mutant (a fake broken on
# purpose, see harness.c) and requires the harness to fail it. Writes
# only below the work directory.
set -euo pipefail

lwip=$1
work=$2
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}
# Each mutant and the case that must catch it.
expect=(
  "timer expires on the exact millisecond"
  "udp delivery in and out"
  "allocation failures: receive pbuf"
  "netif output error"
)

mkdir -p "$work"
mapfile -t srcs < <(find "$lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                    find "$lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort)
test "${#srcs[@]}" -gt 15

common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation
        -I "$here/include" -I "$lwip/src/include"
        -Wl,--wrap=mem_malloc,--wrap=mem_free,--wrap=memp_malloc,--wrap=memp_free)

build() { # name, extra flags...
  local name=$1; shift
  "$cc" "${common[@]}" "$@" -o "$work/$name" "$here/harness.c" "${srcs[@]}"
}

status=0
build sanitized -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
if ASAN_OPTIONS=detect_leaks=1 "$work/sanitized"; then
  echo "ok   build sanitized (status 0)"
else
  echo "FAIL build sanitized"; status=1
fi

build plain -O2
if "$work/plain" > "$work/plain.log" 2>&1; then
  echo "ok   build plain (status 0)"
else
  cat "$work/plain.log"; echo "FAIL build plain"; status=1
fi

for m in $(seq 1 "${#expect[@]}"); do
  build "mutant$m" -O1 -DMUTANT="$m"
  if "$work/mutant$m" > "$work/mutant$m.log" 2>&1; then
    cat "$work/mutant$m.log"
    echo "FAIL mutant $m was not caught"; status=1
  else
    caught=$(grep -m1 "^FAIL " "$work/mutant$m.log" || true)
    if [[ "$caught" == "FAIL ${expect[m-1]}"* ]]; then
      echo "ok   mutant $m caught by: ${expect[m-1]}"
    else
      cat "$work/mutant$m.log"
      echo "FAIL mutant $m failed elsewhere: $caught"; status=1
    fi
  fi
done

if [ "$status" -eq 0 ]; then
  echo "lwip raw harness: ok"
fi
exit "$status"
