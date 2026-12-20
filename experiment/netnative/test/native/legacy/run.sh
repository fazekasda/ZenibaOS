#!/usr/bin/env bash
# N41: build and run the legacy facade host test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree> <work directory>
#
# Needs rustc, make and a C compiler on PATH. Copies firmware/src/net/
# transfer.rs and the leaves it uses unchanged next to legacy_bridge.rs and
# builds them as one static library, builds the pinned MicroPython unix port
# with the facade, zeniba_ops.c and the _zlgtest binding (variant
# zeniba-netlegacy, AddressSanitizer and UBSan), and runs test_legacy.py on
# it with the V1 service and facade modules as the oracle. Then plants each
# mutant below in place in the stable runtime copy, rebuilds only what changed,
# restores the original and requires the named case to fail it. Writes only
# below the work directory.
set -euo pipefail

root=$1
mpy=$2
work=$3
here=$(cd "$(dirname "$0")" && pwd)
rs=$root/firmware/src/net
runtime=$root/firmware/runtime
variant=zeniba-netlegacy
jobs=${JOBS:-4}

# Each mutant: the case that must catch it, then a sed expression on
# zeniba_net_legacy.c.
mutants=(
  "download_events|s/^    if (op == 0) {/    if (op == 1u << 31) {/"
  "direct_events_with_eight_entries|s/^    open.op = entry;/    { uint32_t h_; if (zo_open(slot, generation, ZO_KIND_NATIVE, \&h_) != ZO_OK) raise_net(\"no free operation handle\"); }\n    open.op = entry;/"
  "callback_open_failures|s/^    if (zo_close(handle, slot, generation) == ZO_OK) {/    if (0) {/"
  "download_events|s/(void)svc->close(service_ctx, \&self->ref);/;/"
  "owner_rules|s/(slot != self->slot || generation != self->generation)/(0)/"
  "stopped_owner_without_a_post|s/service->owner_stopped(service_ctx, slot, generation);/;/"
  "differential_arguments|s/return mp_obj_int_sign(o) < 0 ? INT32_MIN : INT32_MAX;/return 1;/"
  "object_failure_rolls_back|s/(void)svc->close(service_ctx, \&result.info.ref);/;/"
  "owner_rules|s/if (c->ref.sequence == info->ref.sequence \&\&/if (0 \&\& c->ref.sequence == info->ref.sequence \&\&/"
  "shape_and_ticks|s/>> 16) \& 0xFFu/>> 15) \& 0xFFu/"
  "callback_path|s/if (self->op != 0 \&\& current_instance(\&slot, \&generation)) {/if (0) {/"
  "callback_path|s/rc = zo_signal(op) == ZO_OK ? ZNLG_POST_OK : ZNLG_POST_STALE;/rc = zo_signal(op) == ZO_OK ? ZNLG_POST_OK : ZNLG_POST_FULL;/"
)

mkdir -p "$work"

rules() { # output dir
  rm -rf "$1"
  mkdir -p "$1/net/http"
  cp "$here/legacy_bridge.rs" "$1/"
  cp "$rs/abi.rs" "$rs/schedule.rs" "$rs/transfer.rs" "$1/net/"
  cp "$rs/http/body.rs" "$rs/http/head.rs" "$rs/http/legacy.rs" "$1/net/http/"
  chmod -R u+w "$1"
  rustc --edition 2024 --crate-type staticlib -C panic=abort -O \
    -o "$1/liblegacy.a" "$1/legacy_bridge.rs"
}
rules "$work/rules"
echo "ok   bridge library from transfer.rs"

if [ ! -d "$work/mp" ]; then
  cp -R --no-preserve=mode "$mpy" "$work/mp"
fi
mkdir -p "$work/mp/ports/unix/variants/$variant"
cp -R "$here/unix-variant/." "$work/mp/ports/unix/variants/$variant/"

# The V1 oracle: the service and facade modules, unchanged.
mkdir -p "$work/oracle"
cp "$root/experiment/network-service/zeniba_net.py" "$root/experiment/refapps/zeniba_netapi.py" "$work/oracle/"

build() { # runtime directory
  # Delete qstr.i.last so make preprocesses all sources; the incremental
  # one-source path trips makeqstrdefs.py when a header comes first.
  rm -f "$work/mp/ports/unix/build-$variant/genhdr/qstr.i.last"
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant \
    USER_C_MODULES="$here/usermod" ZENIBA_LEGACY_LIB="$work/rules/liblegacy.a" \
    ZENIBA_RUNTIME_DIR="$1" >> "$work/build-log" 2>&1 || { cat "$work/build-log"; return 1; }
}
exe=$work/mp/ports/unix/build-$variant/micropython
runtime_copy() { # stable directory; other files stay for incremental builds
  mkdir -p "$1"
  cp -f "$runtime"/zeniba_net_legacy.[ch] "$runtime"/zeniba_ops.[ch] "$runtime"/zeniba_ipc_py.h \
    "$runtime"/zeniba_op_open.h "$1/"
  chmod -R u+w "$1"
}
restore_runtime() { # file name
  cp -f "$runtime/$1" "$work/runtime/$1"
}
verify_runtime() {
  local f
  for f in zeniba_net_legacy.c zeniba_net_legacy.h zeniba_ops.c zeniba_ops.h \
    zeniba_ipc_py.h zeniba_op_open.h; do
    cmp -s "$runtime/$f" "$work/runtime/$f" || { echo "FAIL runtime $f differs from the original"; status=1; }
  done
}

status=0
runtime_copy "$work/runtime"
build "$work/runtime"
echo "ok   unix port built"

run_test() { # output file
  MICROPYPATH="$work/oracle" ASAN_OPTIONS=detect_leaks=0 timeout -k 5 600 "$exe" "$here/test_legacy.py" > "$1" 2>&1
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
  cp -f "$runtime/zeniba_net_legacy.c" "$work/runtime/zeniba_net_legacy.c"
  sed -i "$edit" "$work/runtime/zeniba_net_legacy.c"
  if cmp -s "$runtime/zeniba_net_legacy.c" "$work/runtime/zeniba_net_legacy.c"; then
    restore_runtime zeniba_net_legacy.c
    echo "FAIL mutant $m did not apply"
    status=1
    continue
  fi
  if ! build "$work/runtime"; then
    restore_runtime zeniba_net_legacy.c
    echo "FAIL mutant $m did not build"
    status=1
    continue
  fi
  rc=0
  run_test "$work/mutant$m.log" || rc=$?
  restore_runtime zeniba_net_legacy.c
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
  echo "legacy facade host tests: ok"
fi
exit "$status"
