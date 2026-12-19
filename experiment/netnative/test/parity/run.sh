#!/usr/bin/env bash
# N46: build the N45 production-service port once and compare the native
# service with the V1 traces through the parity scenarios.
#
# usage: run.sh <repository root> <pinned MicroPython source tree>
#               <pinned lwIP source tree> <pinned cyw43-driver source tree>
#               <pinned Mbed TLS source tree> <work directory> [mode]
#
# Reuses the N45 service_workflow build, usermod and staged shell fixtures.
# The production service and its bindings, leaves, lwIP and Mbed TLS are
# unchanged. Each scenario runs on the same unix port build in a fresh
# process; compare.py checks its trace against test/parity/v1 and the
# documented expected differences. mode=rebuild skips the comparison for a
# caller that has changed the source. Nothing is written outside <work>.
set -euo pipefail

root=$1
mpy=$2
lwip=$3
cyw43=$4
mbed=$5
work=$6
mode=${7:-normal}
here=$(cd "$(dirname "$0")" && pwd)
jobs=${JOBS:-4}
workflow="$root/experiment/netnative/test/native/service_workflow"

mkdir -p "$work"

# One port build shared by every scenario: the N45 service_workflow build and
# staged shell, usermod, fakes and fixtures.
JOBS="$jobs" bash "$workflow/run.sh" "$root" "$mpy" "$lwip" "$cyw43" "$mbed" \
  "$work" stage > "$work/parity-build.log" 2>&1 || { cat "$work/parity-build.log"; exit 1; }
cat "$work/parity-build.log"
grep -qx 'ok   port and fixtures staged' "$work/parity-build.log"

fixtures="$work/fixtures"
head -c 300 "$fixtures/body.bin" > "$fixtures/body-300.bin"
head -c 4096 "$fixtures/body.bin" > "$fixtures/body-4096.bin"
exe="$work/mp/ports/unix/build-zeniba-netsvcwf/micropython"
test -x "$exe"

traces="$work/traces"
rm -rf "$traces"
mkdir -p "$traces"

SCENARIOS="legacy_good legacy_chunked legacy_refused legacy_cancelled clock_sync \
time_beside_transfer owner_stop home sleep handover_queue trial_failed usb wake reconnect \
save_during_download two_transfer tls_unset_clock tls_wrong_name tls_untrusted settings_mutants"

run_case() {
  local case=$1
  local dir=$2
  local log=$3
  local out="$dir/$case.json"
  local rc=0
  MICROPYPATH="$work/pylib:$root/experiment/launcher/test" \
  ASAN_OPTIONS=detect_leaks=0:exitcode=1 UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
    timeout -k 5 300 "$exe" -X heapsize=96M "$here/test_parity.py" \
    "$work/src" "$work/fakes" "$root/experiment/volumes/test" "$fixtures" "$root" \
    native "$case" "$out" > "$log" 2>&1 || rc=$?
  if [ "$rc" -ne 0 ] || [ ! -s "$out" ]; then
    cat "$log"
    echo "FAIL parity scenario $case (exit $rc)"
    return 1
  fi
  if grep -qE 'AddressSanitizer|runtime error:' "$log"; then
    cat "$log"
    echo "FAIL parity scenario $case: sanitizer report"
    return 1
  fi
  echo "ok parity scenario $case"
}

for case in $SCENARIOS; do
  run_case "$case" "$traces" "$traces/$case.log"
done

python3 -I "$here/compare.py" --v1 "$here/v1" --native "$traces" > "$work/compare.log"
cat "$work/compare.log"
grep -qx 'parity compare: ok' "$work/compare.log"

if [ "$mode" != normal ] || [ "${PARITY_SKIP_MUTANT:-0}" = 1 ]; then
  echo "parity: ok"
  exit 0
fi

# Plant one real divergence in the production service: duplicate every
# EV_END notification. The comparison must catch the extra terminal event
# as an undocumented difference, without a sanitizer or build error.
service="$root/firmware/runtime/zeniba_net_service.c"
cp "$service" "$work/zeniba_net_service.c.orig"
restore() {
  cp "$work/zeniba_net_service.c.orig" "$service"
}
trap restore EXIT
python3 - "$service" <<'PYEOF'
import sys
p = sys.argv[1]
s = open(p).read()
old = "    return znlg_notify((uint8_t)slot, generation, op, (uint16_t)kind, arg);"
new = ("    int32_t rc = znlg_notify((uint8_t)slot, generation, op, (uint16_t)kind, arg);\n"
       "    if (rc == 0 && kind == 0x4E02) {\n"
       "        (void)znlg_notify((uint8_t)slot, generation, op, (uint16_t)kind, arg);\n"
       "    }\n"
       "    return rc;")
if s.count(old) != 1:
    raise SystemExit("mutant pattern found %d times" % s.count(old))
open(p, "w").write(s.replace(old, new))
PYEOF
JOBS="$jobs" bash "$workflow/run.sh" "$root" "$mpy" "$lwip" "$cyw43" "$mbed" \
  "$work" rebuild > "$work/mutant-build.log" 2>&1 || { cat "$work/mutant-build.log"; exit 1; }
grep -qx 'ok   unix port rebuilt' "$work/mutant-build.log"
mutant="$work/mutant-traces"
rm -rf "$mutant"
mkdir -p "$mutant"
run_case legacy_good "$mutant" "$mutant/legacy_good.log" >/dev/null
cmp_rc=0
python3 -I "$here/compare.py" --v1 "$here/v1" --native "$mutant" --only legacy_good \
  > "$work/mutant-compare.log" 2>&1 || cmp_rc=$?
restore
cat "$work/mutant-compare.log"
[ "$cmp_rc" -ne 0 ]
grep -q '^FAIL compare legacy_good: undocumented difference at /events/' "$work/mutant-compare.log"
! grep -qE 'AddressSanitizer|runtime error:' "$work/mutant-traces/legacy_good.log"
echo "ok parity mutant caught by: legacy_good"
echo "parity: ok"
