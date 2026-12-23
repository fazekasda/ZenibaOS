#!/usr/bin/env bash
# N22: build and run the station adapter host harness.
#
# usage: run.sh <firmware/net> <pinned cyw43-driver> <pinned lwIP> <work directory>
#
# Compiles firmware/net/station.c unchanged against the pinned cyw43.h and
# lwIP headers. Builds harness.c with it and the unmodified lwIP core twice,
# once with AddressSanitizer and UndefinedBehaviorSanitizer and once
# optimised without them, and runs both. Then copies station.c, plants one
# defect per mutant and requires the named case to fail each one. With
# ARM_CC set, also compiles station.c for the Cortex-M33 with the soft-float
# ABI. Writes only below the work directory.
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

includes=(-I "$here/include" -I "$net" -I "$cyw43/src" -I "$lwip/src/include")
common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation "${includes[@]}")

build() { # name, station.c, extra flags...
  local name=$1 station=$2; shift 2
  "$cc" "${common[@]}" "$@" -o "$work/$name" "$here/harness.c" "$station" \
    "$net/ipconfig.c" "${srcs[@]}"
}

status=0
build sanitized "$net/station.c" -O1 -g -fno-omit-frame-pointer \
  -fsanitize=address,undefined -fno-sanitize-recover=all
if ASAN_OPTIONS=detect_leaks=1 "$work/sanitized"; then
  echo "ok   build sanitized (status 0)"
else
  echo "FAIL build sanitized"; status=1
fi

build plain "$net/station.c" -O2
if "$work/plain" > "$work/plain.log" 2>&1; then
  echo "ok   build plain (status 0)"
else
  cat "$work/plain.log"; echo "FAIL build plain"; status=1
fi

if [ -n "${ARM_CC:-}" ]; then
  if "$ARM_CC" -std=gnu11 -Wall -Wextra -Werror -Os -mcpu=cortex-m33 -mthumb \
       -mfloat-abi=soft "${includes[@]}" -c -o "$work/station-arm.o" "$net/station.c"; then
    echo "ok   build arm (cortex-m33, soft-float)"
  else
    echo "FAIL build arm"; status=1
  fi
fi

# Each mutant: the first case that must catch it, the text it replaces and the
# replacement. sed -z lets a pattern span lines.
mutants=(
  "power before association|st->power_applied = pm == 0;|st->power_applied = true;"
  "stale GOT_IP|if (!fresh \\|\\| address == 0) {|if (address == 0) {"
  "changed address|} else if (st->up_address != 0 \\&\\& (renumbered \\|\\| st->up_address != address)) {|} else if (st->up_address != 0 \\&\\& renumbered) {"
  "fresh lease after leave|dhcp_release_and_stop(n);|(void)n;"
  "driver refusal|obs.refused = st->refused;|obs.refused = false;"
  "rssi failure|st->rssi_ok = rc == 0 \\&\\&|st->rssi_ok = (rc, 1) \\&\\&"
  "radio command rate|sys_now() - st->rssi_ms >= period|1"
  "radio readings follow|st->unanswered = false;\\n    forget_radio_readings(st);|st->unanswered = false;"
  "radio readings follow|if (obs.reading != ZN_STATION_UP) {\\n        forget_radio_readings(st);|if (obs.reading != ZN_STATION_UP) {"
  "radio readings follow|st->refused = false;\\n    forget_radio_readings(st);|st->refused = false;"
  "channel and bssid|uint32_t channel = cfg->channel == 0 ? CYW43_CHANNEL_NONE : cfg->channel;|uint32_t channel = cfg->channel;"
  "fresh lease after leave|dhcp_start(n);\\n    }\\n    CYW43_THREAD_EXIT;|dhcp_start(n);\\n    }"
  "snapshot keeps the address step|zn_station_observe(&copy, snap)|zn_station_observe(st, snap)"
  "silent radio found|return st->silent >= ZN_STATION_SILENT_LIMIT;|return st->silent > ZN_STATION_SILENT_LIMIT;"
  "rssi failure|st->silent = 0;\\n        st->suspect = false;|st->suspect = false;"
  "join asks a silent radio first|if (st->silent != 0 .. st->suspect) {|if (0) {"
  "restart the radio|n->linkoutput = drop_output;|n->linkoutput = 0 ? drop_output : n->linkoutput;"
  "silent for good|cyw43_ll_deinit(\\&cyw->cyw43_ll);|(void)0;"
  "silent for good|cyw43_ll_init(\\&cyw->cyw43_ll, cyw);|(void)0;"
  "access point|if (ap) {|if (0) {"
  "leave with the driver down|if (driver_up) {|if (true) {"
)

m=0
for row in "${mutants[@]}"; do
  m=$((m + 1))
  IFS='|' read -r expect from to <<< "$row"
  mkdir -p "$work/mutant$m"
  sed -z "s|$from|$to|" "$net/station.c" > "$work/mutant$m/station.c"
  if cmp -s "$net/station.c" "$work/mutant$m/station.c"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m/run" "$work/mutant$m/station.c" -O1 -Wno-unused-variable \
    -Wno-unused-but-set-variable -Wno-unused-value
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
  echo "station harness: ok"
fi
exit "$status"
