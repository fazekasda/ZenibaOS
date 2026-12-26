#!/usr/bin/env bash
# N46: build the N45 production-service port once, regenerate the V1 traces
# by actually running V1, run the native scenarios and compare the two.
#
# usage: run.sh <repository root> <pinned MicroPython source tree>
#               <pinned lwIP source tree> <pinned cyw43-driver source tree>
#               <pinned Mbed TLS source tree> <work directory>
#               <V1 netcfg unix port binary> <V1 shell unix port binary> [mode]
#
# Reuses the N45 service_workflow build, usermod and staged shell fixtures.
# The V1 traces are regenerated every run by v1_run.py:
#   * N01 legacy replay (experiment/netnative/test/legacy/run.py --json)
#   * N02 system traces (experiment/netnative/test/system/*.py)
#   * the S06 wifi_network fixture on the V1 netcfg unix port
#   * V1 scenarios for time/two transfers, TLS fail-closed, Settings and wake
# No checked-in V1 fixture is used. compare.py compares the regenerated V1
# traces with the native traces, allowing only the documented expected
# differences. Two mutants are then proved:
#   * an edited V1 trace value must fail the comparison;
#   * a duplicate-EV_END mutant of zeniba_net_service.c must fail it.
set -euo pipefail

root=$1
mpy=$2
lwip=$3
cyw43=$4
mbed=$5
work=$6
netcfg_upy=$7
shell_upy=$8
mode=${9:-normal}
here=$(cd "$(dirname "$0")" && pwd)
jobs=${JOBS:-4}
workflow="$root/experiment/netnative/test/native/service_workflow"

mkdir -p "$work"

# One native port build shared by every native scenario.
JOBS="$jobs" bash "$workflow/run.sh" "$root" "$mpy" "$lwip" "$cyw43" "$mbed" \
  "$work" stage > "$work/parity-build.log" 2>&1 || { cat "$work/parity-build.log"; exit 1; }
cat "$work/parity-build.log"
grep -qx 'ok   port and fixtures staged' "$work/parity-build.log"

fixtures="$work/fixtures"
head -c 300 "$fixtures/body.bin" > "$fixtures/body-300.bin"
head -c 4096 "$fixtures/body.bin" > "$fixtures/body-4096.bin"
exe="$work/mp/ports/unix/build-zeniba-netsvcwf/micropython"
test -x "$exe"

# Regenerate every V1 trace by running V1.
v1="$work/v1-traces"
rm -rf "$v1" "$work/v1-work"
python3 -I "$here/v1_run.py" --root "$root" --netcfg-upy "$netcfg_upy" \
  --shell-upy "$shell_upy" --work "$work/v1-work" --out "$v1" \
  > "$work/v1-build.log" 2>&1 || { cat "$work/v1-build.log"; echo "FAIL parity v1 traces"; exit 1; }
cat "$work/v1-build.log"
test "$(grep -c '^wrote ' "$work/v1-build.log")" -eq 20
echo "ok parity v1 traces: 20"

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

python3 -I "$here/compare.py" --v1 "$v1" --native "$traces" > "$work/compare.log"
cat "$work/compare.log"
grep -qx 'parity compare: ok' "$work/compare.log"

if [ "$mode" != normal ] || [ "${PARITY_SKIP_MUTANT:-0}" = 1 ]; then
  echo "parity: ok"
  exit 0
fi

# Mutant 1 (V1 side / comparator path): edit one regenerated V1 value. The
# comparison must fail at that path, proving a hand-edited fixture or a
# dropped/changed field cannot pass.
mv1="$work/mutant-v1"
rm -rf "$mv1"
cp -R "$v1" "$mv1"
python3 - "$mv1/legacy_good.json" <<'PYEOF'
import json
import sys
p = sys.argv[1]
doc = json.load(open(p))
doc["result"]["status"] = 7
with open(p, "w") as f:
    json.dump(doc, f)
PYEOF
v1_rc=0
python3 -I "$here/compare.py" --v1 "$mv1" --native "$traces" --only legacy_good \
  > "$work/mutant-v1-compare.log" 2>&1 || v1_rc=$?
cat "$work/mutant-v1-compare.log"
[ "$v1_rc" -ne 0 ]
grep -q '^FAIL compare legacy_good: undocumented difference at /result/status' "$work/mutant-v1-compare.log"
echo "ok parity mutant caught by: v1 trace edit"

# Mutant 2 (native side): duplicate every EV_END notification in the
# production service. The comparison must catch the extra terminal delivery
# (it arrives after close, so it is recorded in after_close) without a
# sanitizer or build error.
service="$root/firmware/runtime/zeniba_net_service.c"
cp "$service" "$work/zeniba_net_service.c.orig"
handover="$root/firmware/runtime/zeniba_net_handover.c"
cp "$handover" "$work/zeniba_net_handover.c.orig"
legacy="$root/firmware/runtime/zeniba_net_legacy.c"
cp "$legacy" "$work/zeniba_net_legacy.c.orig"
staged_shell="$work/src/zeniba_shell.py"
cp "$staged_shell" "$work/zeniba_shell.py.orig"
restore() {
  cp "$work/zeniba_net_service.c.orig" "$service"
  cp "$work/zeniba_net_handover.c.orig" "$handover"
  cp "$work/zeniba_net_legacy.c.orig" "$legacy"
  cp "$work/zeniba_shell.py.orig" "$staged_shell"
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
python3 -I "$here/compare.py" --v1 "$v1" --native "$mutant" --only legacy_good \
  > "$work/mutant-compare.log" 2>&1 || cmp_rc=$?
cp "$work/zeniba_net_service.c.orig" "$service"
cat "$work/mutant-compare.log"
[ "$cmp_rc" -ne 0 ]
grep -q '^FAIL compare legacy_good: undocumented difference at /after_close/' "$work/mutant-compare.log"
! grep -qE 'AddressSanitizer|runtime error:' "$work/mutant-traces/legacy_good.log"
echo "ok parity mutant caught by: legacy_good"

# Mutant 3 (native side): after the queue drains, the handover succeeds
# but retries EV_NET a second time (a double retry). The exact (V1, native)
# expected-difference values must reject the changed accepted/post counts.
python3 - "$handover" <<'PYEOF'
import sys
p = sys.argv[1]
s = open(p).read()
old = """        if (rc == ZNLG_POST_OK) {
            st.stage = STAGE_DONE;
            stats.posts++;
        } else if (rc == ZNLG_POST_FULL) {"""
new = """        if (rc == ZNLG_POST_OK) {
            st.stage = STAGE_DONE;
            stats.posts++;
            if (gen == 1 && znlg_port_post(ZNH_SLOT, gen, ZNLG_EV_NET, 0) == ZNLG_POST_OK) {
                stats.posts++;
            }
        } else if (rc == ZNLG_POST_FULL) {"""
if s.count(old) != 1:
    raise SystemExit("handover mutant pattern found %d times" % s.count(old))
open(p, "w").write(s.replace(old, new))
PYEOF
JOBS="$jobs" bash "$workflow/run.sh" "$root" "$mpy" "$lwip" "$cyw43" "$mbed" \
  "$work" rebuild > "$work/mutant-handover-build.log" 2>&1 || { cat "$work/mutant-handover-build.log"; exit 1; }
grep -qx 'ok   unix port rebuilt' "$work/mutant-handover-build.log"
mutant="$work/mutant-handover-traces"
rm -rf "$mutant"
mkdir -p "$mutant"
run_case handover_queue "$mutant" "$mutant/handover_queue.log" >/dev/null
cmp_rc=0
python3 -I "$here/compare.py" --v1 "$v1" --native "$mutant" --only handover_queue \
  > "$work/mutant-handover-compare.log" 2>&1 || cmp_rc=$?
cp "$work/zeniba_net_handover.c.orig" "$handover"
cat "$work/mutant-handover-compare.log"
[ "$cmp_rc" -ne 0 ]
grep -q '^FAIL compare handover_queue: expected-difference values changed at /counters/accepted (handover-retry): expected V1=1 native=2, got V1=1 native=3' "$work/mutant-handover-compare.log"
! grep -qE 'AddressSanitizer|runtime error:' "$work/mutant-handover-traces/handover_queue.log"
echo "ok parity mutant caught by: handover retry twice"

# Mutant 4 (native side): close() delivers one stale EV_READABLE after the
# owner cancelled. The worker must observe it in after_close and the
# comparison must reject it.
python3 - "$legacy" <<'PYEOF'
import sys
p = sys.argv[1]
s = open(p).read()
old = """    if (svc != NULL) {
        (void)svc->close(service_ctx, &self->ref);
    }
    // The owner also gives back its operation handle, which drops a"""
new = """    if (svc != NULL) {
        (void)svc->close(service_ctx, &self->ref);
    }
    (void)znlg_notify(self->slot, self->generation, 0, 0x4E01, self->id);
    // The owner also gives back its operation handle, which drops a"""
if s.count(old) != 1:
    raise SystemExit("legacy mutant pattern found %d times" % s.count(old))
open(p, "w").write(s.replace(old, new))
PYEOF
JOBS="$jobs" bash "$workflow/run.sh" "$root" "$mpy" "$lwip" "$cyw43" "$mbed" \
  "$work" rebuild > "$work/mutant-stale-build.log" 2>&1 || { cat "$work/mutant-stale-build.log"; exit 1; }
grep -qx 'ok   unix port rebuilt' "$work/mutant-stale-build.log"
mutant="$work/mutant-stale-traces"
rm -rf "$mutant"
mkdir -p "$mutant"
run_case legacy_cancelled "$mutant" "$mutant/legacy_cancelled.log" >/dev/null
cmp_rc=0
python3 -I "$here/compare.py" --v1 "$v1" --native "$mutant" --only legacy_cancelled \
  > "$work/mutant-stale-compare.log" 2>&1 || cmp_rc=$?
cp "$work/zeniba_net_legacy.c.orig" "$legacy"
# Restore the clean binary before the Python-only wake mutant runs.
JOBS="$jobs" bash "$workflow/run.sh" "$root" "$mpy" "$lwip" "$cyw43" "$mbed" \
  "$work" rebuild > "$work/mutant-restore-build.log" 2>&1 || { cat "$work/mutant-restore-build.log"; exit 1; }
grep -qx 'ok   unix port rebuilt' "$work/mutant-restore-build.log"
cat "$work/mutant-stale-compare.log"
[ "$cmp_rc" -ne 0 ]
grep -q '^FAIL compare legacy_cancelled: undocumented difference at /after_close/' "$work/mutant-stale-compare.log"
! grep -qE 'AddressSanitizer|runtime error:' "$work/mutant-stale-traces/legacy_cancelled.log"
echo "ok parity mutant caught by: stale EV_READABLE after close"

# Mutant 5 (native side): wake starts the service twice. The cumulative
# observed start sequence must differ from V1 ["boot", "wake"].
python3 - "$staged_shell" <<'PYEOF'
import sys
p = sys.argv[1]
s = open(p).read()
old = """        self.start_saved(sel["worker"], sel["foreground"])
        self.start_network()
        return True"""
# The extra start comes before the worker: shutdown() refuses beside one.
new = """        self.start_network()
        if self.svc is not None:
            self.svc.shutdown()
            self.svc = None
        self.start_saved(sel["worker"], sel["foreground"])
        self.start_network()
        return True"""
if s.count(old) != 1:
    raise SystemExit("staged shell mutant pattern found %d times" % s.count(old))
open(p, "w").write(s.replace(old, new))
PYEOF
mutant="$work/mutant-wake-traces"
rm -rf "$mutant"
mkdir -p "$mutant"
run_case wake "$mutant" "$mutant/wake.log" >/dev/null
cmp_rc=0
python3 -I "$here/compare.py" --v1 "$v1" --native "$mutant" --only wake \
  > "$work/mutant-wake-compare.log" 2>&1 || cmp_rc=$?
cp "$work/zeniba_shell.py.orig" "$staged_shell"
cat "$work/mutant-wake-compare.log"
[ "$cmp_rc" -ne 0 ]
grep -q '^FAIL compare wake: undocumented difference at /counters/start_sequence/len: V1=2 native=3' "$work/mutant-wake-compare.log"
! grep -qE 'AddressSanitizer|runtime error:' "$work/mutant-wake-traces/wake.log"
echo "ok parity mutant caught by: wake starts twice"
echo "parity: ok"
