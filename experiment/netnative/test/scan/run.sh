#!/usr/bin/env bash
# N25: build and run the scan table host tests.
#
# usage: run.sh <repo root> <pinned cyw43-driver> <pinned lwIP> <work directory>
#
# 1. harness.c: the BSSID projection of firmware/net/scan.c against the SET05
#    scripted driver stub, with ASan and UBSan and plain at -O2.
# 2. The SET05 host test, experiment/network-service/test/host_scan.c,
#    unchanged against firmware/net/scan.c at -O0 and -O2 with sanitizers.
# 3. diff.c: the same generated scripts through the SET05 table and through
#    scan.c; the printed SET05 results must be identical.
# 4. With ARM_CC set: scan.c with the device binding scan_port.h compiles
#    against the pinned cyw43.h for the Cortex-M33 with the soft-float ABI,
#    and the object references nothing but the driver, the lock and memcmp, memcpy
#    and memset, so its callback cannot allocate.
# 5. Planted defects in copies of scan.c; the named case must fail each.
# Writes only below the work directory.
set -euo pipefail

root=$1
cyw43=$2
lwip=$3
work=$4
here=$root/experiment/netnative/test/scan
net=$root/firmware/net
stub=$root/experiment/network-service/test/scan_stub
set05=$root/experiment/network-service
cc=${CC:-cc}
san=(-fsanitize=address,undefined -fno-sanitize-recover=all)
common=(-std=c11 -Wall -Wextra -Werror)
mkdir -p "$work"
status=0

build() { # output, scan.c, extra flags...
  local out=$1 scan=$2; shift 2
  "$cc" "${common[@]}" "$@" -I "$here/include" -I "$stub" -I "$net" \
    -o "$out" "$here/harness.c" "$scan"
}

build "$work/sanitized" "$net/scan.c" -O1 -g "${san[@]}"
if "$work/sanitized"; then echo "ok   build sanitized (status 0)"; else echo "FAIL build sanitized"; status=1; fi
build "$work/plain" "$net/scan.c" -O2
if "$work/plain" > "$work/plain.log" 2>&1; then
  echo "ok   build plain (status 0)"
else
  cat "$work/plain.log"; echo "FAIL build plain"; status=1
fi

# -Wno-cpp: a hardened compiler warns that _FORTIFY_SOURCE needs -O.
for opt in "-O0 -Wno-cpp" -O2; do
  "$cc" "${common[@]}" $opt "${san[@]}" -I "$here/legacy" -I "$here/include" -I "$stub" -I "$net" \
    -o "$work/host_scan${opt%% *}" "$set05/test/host_scan.c" "$net/scan.c"
  if "$work/host_scan${opt%% *}" > "$work/host_scan${opt%% *}.log" 2>&1 && grep -qx 'host_scan: ok' "$work/host_scan${opt%% *}.log"; then
    echo "ok   SET05 host_scan $opt ($(grep -c '^ok ' "$work/host_scan${opt%% *}.log") cases)"
  else
    cat "$work/host_scan${opt%% *}.log"; echo "FAIL SET05 host_scan $opt"; status=1
  fi
done

"$cc" "${common[@]}" -O1 "${san[@]}" -I "$stub" -I "$set05/c" -o "$work/diff-set05" \
  "$here/diff.c" "$set05/c/zeniba_scan.c"
"$cc" "${common[@]}" -O1 "${san[@]}" -I "$here/legacy" -I "$here/include" -I "$stub" -I "$net" \
  -o "$work/diff-n25" "$here/diff.c" "$net/scan.c"
lines=0
for seed in 1 3 5 7 9 11 13 15; do
  "$work/diff-set05" "$seed" 400 > "$work/diff-set05.$seed"
  "$work/diff-n25" "$seed" 400 > "$work/diff-n25.$seed"
  if ! cmp -s "$work/diff-set05.$seed" "$work/diff-n25.$seed"; then
    diff "$work/diff-set05.$seed" "$work/diff-n25.$seed" | head -20
    echo "FAIL differential seed $seed"; status=1
  fi
  lines=$((lines + $(wc -l < "$work/diff-n25.$seed")))
done
done_scans=$(cat "$work"/diff-n25.* | grep -c '^poll 1 ' || true)
test "$done_scans" -gt 1000
echo "ok   differential against SET05: 8 seeds, 3200 scripts, $lines lines equal"

if [ -n "${ARM_CC:-}" ]; then
  if "$ARM_CC" -std=gnu11 -Wall -Wextra -Werror -Os -mcpu=cortex-m33 -mthumb -mfloat-abi=soft \
       -I "$net" -I "$root/experiment/netnative/test/station/include" -I "$cyw43/src" \
       -I "$lwip/src/include" -c -o "$work/scan-arm.o" "$net/scan.c"; then
    echo "ok   build arm (cortex-m33, soft-float, pinned cyw43.h)"
    undef=$("${ARM_NM:-arm-none-eabi-nm}" -u "$work/scan-arm.o" | awk '{print $2}' | sort | tr '\n' ' ')
    if [ "$undef" = "cyw43_state cyw43_wifi_scan harness_lock_enter harness_lock_exit memcmp memcpy memset " ]; then
      echo "ok   arm references: $undef"
    else
      echo "FAIL arm references: $undef"; status=1
    fi
  else
    echo "FAIL build arm"; status=1
  fi
fi

# Each mutant: the first case that must catch it, the text and its replacement.
mutants=(
  "duplicates|if (rssi > r->rssi) {\\n                \\*r = obs;|if (0) {\\n                *r = obs;"
  "both projections|    add_bss(res, len, hidden, rssi, channel);|    if (!hidden) add_bss(res, len, hidden, rssi, channel);"
  "both projections|        sort_bss();|"
  "sorting|    return memcmp(a->bssid, b->bssid, sizeof(a->bssid));|    return 0;"
  "overflow|    if (compare_bss(\\&obs, last) < 0) {|    if (0) {"
  "overflow|        s.bss_overflow++;|"
  "security|res->auth_mode \\& ZN_SCAN_SEC_KNOWN;|res->auth_mode;"
  "stale|(token != 0 \\&\\& token == s.token \\&\\& s.state == S_DONE) ? s.bss_count|(token != 0 \\&\\& token == s.token) ? s.bss_count"
  "stale|if (s.state != S_RUNNING \\|\\| (uintptr_t)env != s.token \\|\\| res == NULL) {|if (res == NULL) {"
)
m=0
for row in "${mutants[@]}"; do
  m=$((m + 1))
  IFS='|' read -r expect from to <<< "$row"
  mkdir -p "$work/mutant$m"
  sed -z "s|$from|$to|" "$net/scan.c" > "$work/mutant$m/scan.c"
  if cmp -s "$net/scan.c" "$work/mutant$m/scan.c"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "$work/mutant$m/run" "$work/mutant$m/scan.c" -O1 -Wno-unused-function -Wno-unused-variable -Wno-unused-parameter
  if "$work/mutant$m/run" > "$work/mutant$m.log" 2>&1; then
    cat "$work/mutant$m.log"; echo "FAIL mutant $m was not caught"; status=1
  else
    caught=$(grep -m1 "^FAIL " "$work/mutant$m.log" || true)
    if [[ "$caught" == "FAIL $expect:"* ]]; then
      echo "ok   mutant $m caught by: $expect"
    else
      cat "$work/mutant$m.log"; echo "FAIL mutant $m failed elsewhere: $caught"; status=1
    fi
  fi
done

if [ "$status" -eq 0 ]; then
  echo "scan harness: ok"
fi
exit "$status"
