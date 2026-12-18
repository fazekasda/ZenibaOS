#!/usr/bin/env bash
# N49: build and run the access point adapter host harness.
#
# usage: run.sh <firmware/net> <pinned cyw43-driver> <pinned lwIP> <work directory>
#
# Compiles firmware/net/ap.c unchanged against the pinned cyw43.h and lwIP
# headers, with the N22 station harness's port headers. Builds harness.c
# with it and the unmodified lwIP core twice, once with AddressSanitizer and
# UndefinedBehaviorSanitizer and once optimised without them, and runs
# both. Then copies ap.c, plants one defect per mutant and requires the
# named case to fail each one. With ARM_CC set, also compiles ap.c for the
# Cortex-M33 with the soft-float ABI. Writes only below the work directory.
set -euo pipefail

net=$1
cyw43=$2
lwip=$3
work=$4
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}

mkdir -p "$work"
mapfile -t srcs < <(find "$lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                    find "$lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort)
test "${#srcs[@]}" -gt 15

includes=(-I "$here/../station/include" -I "$net" -I "$cyw43/src" -I "$lwip/src/include")
common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation "${includes[@]}")

build() { # name, ap.c, extra flags...
  local name=$1 apc=$2; shift 2
  "$cc" "${common[@]}" "$@" -o "$work/$name" "$here/harness.c" "$apc" "${srcs[@]}"
}

status=0
build sanitized "$net/ap.c" -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
if ASAN_OPTIONS=detect_leaks=1 "$work/sanitized"; then
  echo "ok   build sanitized (status 0)"
else
  echo "FAIL build sanitized"; status=1
fi

build plain "$net/ap.c" -O2
if "$work/plain" > "$work/plain.log" 2>&1; then
  echo "ok   build plain (status 0)"
else
  cat "$work/plain.log"; echo "FAIL build plain"; status=1
fi

if [ -n "${ARM_CC:-}" ]; then
  if "$ARM_CC" -std=gnu11 -Wall -Wextra -Werror -Os -mcpu=cortex-m33 -mthumb \
       -mfloat-abi=soft "${includes[@]}" -c -o "$work/ap-arm.o" "$net/ap.c"; then
    echo "ok   build arm (cortex-m33, soft-float)"
  else
    echo "FAIL build arm"; status=1
  fi
fi

# Each mutant: the first case that must catch it, the text it replaces and the
# replacement. sed -z lets a pattern span lines.
mutants=(
  "invalid key no downgrade|if (cfg->key == NULL) {|if (cfg->key == NULL \\|\\| cfg->key_length == 0) {"
  "invalid key no downgrade|if (cfg->key\\[i\\] < 0x20u \\|\\| cfg->key\\[i\\] > 0x7eu) {|if (cfg->key[i] == 0) {"
  "invalid key no downgrade|cfg->channel > ZN_AP_CHANNEL_MAX|cfg->channel > 14u"
  "open by omission|wipe_driver_key_locked(cyw);\\n    cyw43_wifi_ap_set_ssid|cyw43_wifi_ap_set_ssid"
  "protected mode|uint32_t auth = open ? CYW43_AUTH_OPEN : AP_AUTH_PROTECTED;|uint32_t auth = CYW43_AUTH_OPEN;"
  "configure before activation|if (STA_BIT(cyw) \\|\\| AP_BIT(cyw)) {|if (STA_BIT(cyw)) {"
  "interface bits|bool ready = ap_ready_locked(cyw);\\n    CYW43_THREAD_EXIT;\\n    if (!ready) {|bool ready = bit;\\n    CYW43_THREAD_EXIT;\\n    if (!ready) {"
  "default address|valid \\|= ZN_LINK_HAS_ADDRESS \\| ZN_LINK_HAS_SSID \\| ZN_LINK_HAS_CHANNEL;|valid \\|= ZN_LINK_HAS_ADDRESS \\| ZN_LINK_HAS_SSID \\| ZN_LINK_HAS_CHANNEL \\| ZN_LINK_HAS_GATEWAY;"
  "station limit|ap->max_stations = max > 0 ? max : 0;|ap->max_stations = max;"
  "interface bits|wipe_driver_key_locked(cyw);\\n    CYW43_THREAD_EXIT;\\n    return left|CYW43_THREAD_EXIT;\\n    return left"
  "teardown|bool left = AP_BIT(cyw) \\|\\| netif_listed(\\&cyw->netif\\[CYW43_ITF_AP\\]);|bool left = false;"
  "interface bits|    if (present) {\n        cyw43_wifi_set_up|    if (1) {\n        cyw43_wifi_set_up"
  "invalid key no downgrade|bool ready = ap->active \\&\\& ap_ready_locked(cyw);\\n    CYW43_THREAD_EXIT;\\n\\n    if (snap|bool ready = ap->active \\&\\& ap_ready_locked(cyw);\\n\\n    if (snap"
)

m=0
for row in "${mutants[@]}"; do
  m=$((m + 1))
  IFS='|' read -r expect from to <<< "$row"
  mkdir -p "$work/mutant$m"
  sed -z "s|$from|$to|" "$net/ap.c" > "$work/mutant$m/ap.c"
  if cmp -s "$net/ap.c" "$work/mutant$m/ap.c"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m/run" "$work/mutant$m/ap.c" -O1 -Wno-unused-variable \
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
  echo "ap harness: ok"
fi
exit "$status"
