#!/usr/bin/env bash
# N79: build and run the walk-up example host test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree> <work directory>
#
# Builds the pinned MicroPython unix port with a plain variant (zeniba-walkup,
# AddressSanitizer and UBSan, no frozen modules, no host sockets), runs the
# walk-up example app (examples/walkup/main.py) through test_walkup.py with
# stub znet, _zeniba and display seams, then plants each mutant below in a
# stable copy of the app, restores it and requires the named case to fail.
# Writes only below the work directory.
set -euo pipefail

root=$1
mpy=$2
work=$3
here=$(cd "$(dirname "$0")" && pwd)
example=$root/experiment/netnative/examples/walkup/main.py
variant=zeniba-walkup
jobs=${JOBS:-4}

# Each mutant: the case that must catch it, then a perl substitution on the
# stable copy of examples/walkup/main.py. Every mutant must apply.
mutants=(
  # Label | case that must catch it | perl substitution on the stable copy.
  # The portal is enabled on every listener, ignoring the portal setting.
  'portal_enabled_when_disabled|portal_disabled|s/    set_portal\(S\["want"\]\)/    set_portal(True)/'
  # The portal is never armed after the listener comes up.
  'portal_not_rearmed|link_loss_restores|s/    set_portal\(S\["want"\]\)\n/    pass\n/'
  # Stop does not release the claim, so the saved network is never restored.
  'stop_skips_release|stop_processes|s/    finish\("released", ""\)/    S["phase"] = "released"/'
  # The protected key is put on the page.
  'key_on_page|protected_key|s/\(PAGE_HEAD % \(mode, S\["owner"\]\)\)/(PAGE_HEAD % (mode + " " + str(KEY), S["owner"]))/'
  # An explicit empty key becomes an open hotspot.
  'empty_key_opens|refused_empty_key|s/radio\.hotspot\(SSID, key=KEY\)/radio.hotspot(SSID, key=KEY or None)/'
  # A busy radio shows as a generic failure.
  'busy_as_failed|busy_claim|s/S\["phase"\] = "busy" if errno_of\(err\) == EBUSY else "failed"/S["phase"] = "failed"/'
  # A refused listener on port 80 leaves the AP up: no unwind, no release.
  'port_busy_no_unwind|port_busy|s/        finish\("failed", "Port 80 is busy"\)/        S["phase"] = "failed"\n        S["note"] = "Port 80 is busy"/'
  # A failed portal enable is reported as on.
  'failed_portal_shown_on|portal_result_failure|s/        S\["portal"\] = "failed"\n        S\["note"\] = "Portal failed"/        S["portal"] = "on"\n        S["note"] = "Portal failed"/'
  # A second press replaces the pending request instead of being refused.
  'second_press_replaces|toggle_portal|s/    if S\["op"\] is not None:\n        S\["note"\] = "Portal busy"\n        return\n//'
  # The CLOSED event is ignored: the listener stays recorded and the URL stays up.
  'closed_event_ignored|listener_closed|s/        elif kind == znet\.CLOSED and source is S\["server"\]:/        elif False:/'
  # A failed release is not retried.
  'no_release_retry|release_retry|s/    for attempt in \(1, 2\):/    for attempt in (1,):/'
  # The claim is cleared before the release, so a failed release leaves nothing to retry.
  'claim_cleared_before_release|release_failure|s/    if radio is None:\n        return True\n    for attempt/    if radio is None:\n        return True\n    S["radio"] = None\n    for attempt/'
  # Stop unwinds twice: the watch flag is ignored, so a second stop unwatches again.
  'double_unwatch_on_stop|stop_processes|s/    if S\["watching"\]:/    if True:/; s/    if S\["phase"\] == "released":\n        return\n    finish/    finish/'
  # A refused watch leaves the hotspot up instead of unwinding it.
  'watch_refusal_no_unwind|watch_refused|s/        finish\("failed", "Watch refused"\)/        S["phase"] = "failed"\n        S["note"] = "Watch refused"/'
  # A refused timer leaves the watch and the hotspot up instead of unwinding them.
  'timer_refusal_no_unwind|timer_refused|s/        finish\("failed", "Timer refused"\)/        S["phase"] = "failed"/'
  # The torn-down guard is removed everywhere, so events after unwind() open a listener or change the phase.
  'torn_down_guard_removed|stale_link_up_after_port_busy|s/    return S\["phase"\] in \("released", "failed", "reboot"\)/    return False/'
)

mkdir -p "$work"
if [ ! -d "$work/mp" ]; then
  cp -R --no-preserve=mode "$mpy" "$work/mp"
fi
mkdir -p "$work/mp/ports/unix/variants/$variant"
cp -R "$here/unix-variant/." "$work/mp/ports/unix/variants/$variant/"

build() {
  # Delete qstr.i.last so make preprocesses all sources; the incremental
  # one-source path trips makeqstrdefs.py when a header comes first.
  rm -f "$work/mp/ports/unix/build-$variant/genhdr/qstr.i.last"
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant >> "$work/build-log" 2>&1 \
    || { cat "$work/build-log"; return 1; }
}
exe=$work/mp/ports/unix/build-$variant/micropython

mkdir -p "$work/walkup"
cp -f "$example" "$work/walkup/main.py"

run_test() { # output file
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 300 \
    "$exe" "$here/test_walkup.py" "$work/walkup" > "$1" 2>&1
}

status=0
build
echo "ok   unix port built"

rc=0
run_test "$work/test-log" || rc=$?
cat "$work/test-log"
if [ "$rc" -ne 0 ]; then echo "FAIL test run (exit $rc)"; exit 1; fi
echo "ok   test run (status 0)"

n=0
for entry in "${mutants[@]}"; do
  n=$((n+1))
  IFS='|' read -r label expect edit <<< "$entry"
  cp -f "$example" "$work/walkup/main.py"
  perl -0pi -e "$edit" "$work/walkup/main.py"
  if cmp -s "$example" "$work/walkup/main.py"; then
    echo "FAIL mutant $n did not apply"
    cp -f "$example" "$work/walkup/main.py"
    status=1
    continue
  fi
  rc=0
  run_test "$work/mutant$n.log" || rc=$?
  cp -f "$example" "$work/walkup/main.py"
  if [ "$rc" -eq 0 ]; then
    echo "FAIL mutant $n was not caught"
    cat "$work/mutant$n.log"
    status=1
  elif grep -q "^FAIL $expect:" "$work/mutant$n.log"; then
    echo "ok   mutant $n caught by: $expect ($label)"
  else
    grep -A3 '^FAIL' "$work/mutant$n.log" || tail -n 20 "$work/mutant$n.log"
    echo "FAIL mutant $n failed elsewhere (exit $rc)"
    status=1
  fi
done

if ! cmp -s "$example" "$work/walkup/main.py"; then
  echo "FAIL example copy was not restored"
  status=1
fi

if [ "$status" -eq 0 ]; then
  echo "walkup host tests: ok"
fi
exit "$status"
