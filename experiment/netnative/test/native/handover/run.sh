#!/usr/bin/env bash
# N44: build and run the worker handover host test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree> <work directory>
#
# Builds the pinned MicroPython unix port (variant zeniba-nethandover,
# AddressSanitizer and UBSan) with zeniba_net_handover.c, zeniba_net_legacy.c,
# zeniba_ops.c and the _zhtest binding, runs test_handover.py with the V1
# zeniba_netapi.py hand_over() as the oracle, then plants each mutant below
# in place in the stable runtime copy, rebuilds, restores the original and
# requires the named case to fail it. Writes only below the work directory.
set -euo pipefail

root=$1
mpy=$2
work=$3
here=$(cd "$(dirname "$0")" && pwd)
runtime=$root/firmware/runtime
variant=zeniba-nethandover
jobs=${JOBS:-4}

# Each mutant: the case that must fail first, then a sed expression on
# zeniba_net_handover.c.
mutants=(
  "install_then_post|s/^            st.stage = STAGE_DONE;\$/            st.stage = STAGE_INSTALLED;/"
  "full_queue_retries|s/} else if (rc == ZNLG_POST_FULL) {/} else if (rc == 99) {/"
  "install_then_post|s/const bool stored = wanted \&\& store_facade(slot);/const bool stored = wanted; (void)store_facade;/"
  "service_epoch|s/\&\& st.gen == generation \&\& st.service \&\& st.record_epoch == st.epoch;/\&\& st.service;/"
  "post_recheck|s/if (zeniba_sv_occupant(ZNH_SLOT) == gen \&\& zeniba_sv_phase(ZNH_SLOT) == ZENIBA_PHASE_RUNNING) {/if (1) {/"
  "service_epoch|s/ || st.record_epoch != st.epoch) {/) {/"
  "operation_entries|/bump(mp_obj_is_exact_type/{n;s/return;/nlr_jump(nlr.ret_val);/}"
  "install_then_post|s/if (zo_close(handle, slot, generation) == ZO_OK) {/if (0) {/"
  "early_worker|s/if (!st.service || !running) {/if (!running) {/"
  "install_then_post|s/znlg_port_post(ZNH_SLOT, gen, ZNLG_EV_NET, 0)/znlg_port_post(ZNH_SLOT, gen, ZNLG_EV_READABLE, 0)/"
  "lost_entry|s/if (!zo_live(handle, ZNH_SLOT, gen)) {/if (0) {/"
  "replacement|s/if (st.gen != 0 \&\& st.gen != gen) {/if (0) {/"
)

mkdir -p "$work"
if [ ! -d "$work/mp" ]; then
  cp -R --no-preserve=mode "$mpy" "$work/mp"
fi
mkdir -p "$work/mp/ports/unix/variants/$variant"
cp -R "$here/unix-variant/." "$work/mp/ports/unix/variants/$variant/"

# The V1 oracle, unchanged.
mkdir -p "$work/oracle"
cp "$root/experiment/network-service/zeniba_net.py" "$root/experiment/refapps/zeniba_netapi.py" "$work/oracle/"

build() { # runtime directory
  # Delete qstr.i.last so make preprocesses all sources; the incremental
  # one-source path trips makeqstrdefs.py when a header comes first.
  rm -f "$work/mp/ports/unix/build-$variant/genhdr/qstr.i.last"
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant \
    USER_C_MODULES="$here/usermod" ZENIBA_RUNTIME_DIR="$1" >> "$work/build-log" 2>&1 || { cat "$work/build-log"; return 1; }
}
exe=$work/mp/ports/unix/build-$variant/micropython
runtime_copy() { # stable directory; other files stay for incremental builds
  mkdir -p "$1"
  cp -f "$runtime"/zeniba_net_handover.[ch] "$runtime"/zeniba_net_legacy.[ch] "$runtime"/zeniba_ops.[ch] \
    "$runtime"/zeniba_ipc_py.h "$runtime"/zeniba_op_open.h "$runtime"/zeniba_loader.h \
    "$runtime"/zeniba_supervisor.h "$1/"
  chmod -R u+w "$1"
}
restore_runtime() { # file name
  cp -f "$runtime/$1" "$work/runtime/$1"
}
verify_runtime() {
  local f
  for f in zeniba_net_handover.c zeniba_net_handover.h zeniba_net_legacy.c zeniba_net_legacy.h \
    zeniba_ops.c zeniba_ops.h zeniba_ipc_py.h zeniba_op_open.h zeniba_loader.h zeniba_supervisor.h; do
    cmp -s "$runtime/$f" "$work/runtime/$f" || { echo "FAIL runtime $f differs from the original"; status=1; }
  done
}

status=0
runtime_copy "$work/runtime"
build "$work/runtime"
echo "ok   unix port built"

run_test() { # output file
  MICROPYPATH="$work/oracle" ASAN_OPTIONS=detect_leaks=0 timeout -k 5 600 "$exe" "$here/test_handover.py" > "$1" 2>&1
}
rc=0
run_test "$work/test-log" || rc=$?
cat "$work/test-log"
if [ "$rc" -ne 0 ]; then echo "FAIL test run (exit $rc)"; exit 1; fi
echo "ok   test run (status 0)"

for m in $(seq 1 "${#mutants[@]}"); do
  entry=${mutants[m-1]}
  expect=${entry%%|*}
  edit=${entry#*|}
  # Mutants are planted in the ONE stable runtime directory in place,
  # rebuilt, run, and the original file is always restored afterwards.
  cp -f "$runtime/zeniba_net_handover.c" "$work/runtime/zeniba_net_handover.c"
  sed -i "$edit" "$work/runtime/zeniba_net_handover.c"
  if cmp -s "$runtime/zeniba_net_handover.c" "$work/runtime/zeniba_net_handover.c"; then
    restore_runtime zeniba_net_handover.c
    echo "FAIL mutant $m did not apply"
    status=1
    continue
  fi
  if ! build "$work/runtime"; then
    restore_runtime zeniba_net_handover.c
    echo "FAIL mutant $m does not build"
    status=1
    continue
  fi
  rc=0
  run_test "$work/mutant$m.log" || rc=$?
  restore_runtime zeniba_net_handover.c
  if [ "$rc" -eq 0 ]; then
    echo "FAIL mutant $m was not caught"; status=1
  elif grep -q "^FAIL $expect\$" "$work/mutant$m.log"; then
    echo "ok   mutant $m caught by: $expect"
  else
    grep -A3 '^FAIL' "$work/mutant$m.log" || tail -n 20 "$work/mutant$m.log"
    echo "FAIL mutant $m failed elsewhere (exit $rc)"; status=1
  fi
done
verify_runtime

if [ "$status" -eq 0 ]; then
  echo "handover host tests: ok"
fi
exit "$status"
