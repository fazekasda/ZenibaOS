#!/usr/bin/env bash
# N52: build and run the radio control binding host test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree> <work directory>
#
# Needs rustc, make, perl and a C compiler on PATH. Copies firmware/src/net/
# claim.rs, mode.rs, scan.rs and the leaves they use unchanged next to
# radio_bridge.rs and builds them as one static library, builds the pinned
# MicroPython unix port with znet_radio.c, modznet.c, zeniba_ops.c and the
# _znrtest binding (variant zeniba-netradio, AddressSanitizer and UBSan), and
# runs test_radio.py on it. Then plants each mutant below in place in the
# stable runtime copy or its own Rust rules directory, rebuilds only what
# changed, restores the original and requires the named case to fail it.
# Writes only below the work directory.
set -euo pipefail

root=$1
mpy=$2
work=$3
here=$(cd "$(dirname "$0")" && pwd)
rs=$root/firmware/src/net
runtime=$root/firmware/runtime
variant=zeniba-netradio
jobs=${JOBS:-4}

# Each mutant: the file, the case that must catch it, then a perl
# substitution on the copy.
mutants=(
  'znet_radio.c|claim_rules|s/if \(self->grant\.slot != slot \|\| self->grant\.generation != generation\) \{/if (0) {/'
  'znet_radio.c|claim_rules|s/svc->claim\(service_ctx, slot, generation, a\[0\]\.u_bool,/svc->claim(service_ctx, slot, generation, 1,/'
  'znet_radio.c|argument_rules|s/if \(n < ZNR_KEY_MIN \|\| n > ZNR_KEY_MAX\) \{/if (n > ZNR_KEY_MAX) {/'
  'znet_radio.c|argument_rules|s/if \(c < 1 \|\| c > 14\) \{/if (c > 14) {/'
  'znet_radio.c|hotspot_open_and_protected|s/    wipe\(t, sizeof\(\*t\)\);\n/    wipe(t, 0);\n/'
  'znet_radio.c|info_and_capabilities|s/return valid \? mp_obj_new_bytes\(p, n\) : mp_const_none;/return mp_obj_new_bytes(p, n);/'
  'znet_radio.c|info_and_capabilities|s/    latest = \*snapshot;\n/    \/\/ latest not stored\n/'
  'znet_radio.c|object_failure_rolls_back|s/        if \(fresh\) \{\n            \(void\)svc->release\(service_ctx, &grant\);/        if (0) {\n            (void)svc->release(service_ctx, &grant);/'
  'znet_radio.c|object_failure_rolls_back|s/        if \(fresh\) \{\n            \(void\)svc->release/        if (1) {\n            (void)svc->release/'
  'znet_radio.c|claim_rules|s/        service->owner_stopped\(service_ctx, slot, generation\);/        ;/'
  'znet_radio.c|failed_cleanup_reboots|s/    znr_port_reboot\(\);/    ;/'
  'znet_radio.c|system_priority|s/        service->force_stop\(service_ctx, cause\);/        ;/'
  'znet_radio.c|vm_reset|s/        service->reset\(service_ctx\);/        ;/'
  'mode.rs|station_connect_and_fresh_address|s/if epoch == self\.epoch && sw\.live == Live::Station =>/if sw.live == Live::Station =>/'
  'mode.rs|stalled_scan|s/Kind::Request\(_\) => self\.abort\(Abort::ScanStalled\),/Kind::Request(_) => self.advance(now),/'
  'mode.rs|never_open_on_failure|s/&& report\.protected == protected\n//'
  'mode.rs|failed_cleanup_reboots|s/\(Step::Stop, Event::Stopped\(ok\)\) => \{\n                if !ok \{/(Step::Stop, Event::Stopped(ok)) => {\n                if false \&\& !ok {/'
  'mode.rs|owner_stop_behind_stalled_scan|s/Kind::Release\(_\) \| Kind::Forced => self\.advance\(now\),/Kind::Release(_) | Kind::Forced => self.abort(Abort::ScanStalled),/'
  'radio_bridge.rs|stale_clients_authorization|s/        if !w.live\(g\) \{\n            return E_PERM;\n        \}\n        let l = w.mode.link\(\);/        let l = w.mode.link();/'
  'mode.rs|never_open_on_failure|s/\n                    && report.dhcp_ap_only//'
  'claim.rs|takeover_rules|s/if disruptive && !held\.grant\.takeover \{/if false {/'
)

mkdir -p "$work"

rules() { # output dir, directory with the Rust sources, bridge file
  rm -rf "$1"
  mkdir -p "$1/net"
  cp "${3:-$here/radio_bridge.rs}" "$1/radio_bridge.rs"
  for f in abi claim handles mode scan station; do cp "$2/$f.rs" "$1/net/"; done
  chmod -R u+w "$1"
  rustc --edition 2024 --crate-type staticlib -C panic=abort -O \
    -o "$1/libradio.a" "$1/radio_bridge.rs"
}
rules "$work/rules" "$rs"
echo "ok   bridge library from claim.rs, mode.rs and scan.rs"

if [ ! -d "$work/mp" ]; then
  cp -R --no-preserve=mode "$mpy" "$work/mp"
fi
mkdir -p "$work/mp/ports/unix/variants/$variant"
cp -R "$here/unix-variant/." "$work/mp/ports/unix/variants/$variant/"

build() { # runtime directory, bridge library
  # Delete qstr.i.last so make preprocesses all sources; the incremental
  # one-source path trips makeqstrdefs.py when a header comes first.
  rm -f "$work/mp/ports/unix/build-$variant/genhdr/qstr.i.last"
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant \
    USER_C_MODULES="$here/usermod" ZENIBA_RADIO_LIB="$2" \
    ZENIBA_RUNTIME_DIR="$1" >> "$work/build-log" 2>&1 || { cat "$work/build-log"; return 1; }
}
exe=$work/mp/ports/unix/build-$variant/micropython
runtime_copy() { # stable directory; other files stay for incremental builds
  mkdir -p "$1"
  cp -f "$runtime"/znet_radio.[ch] "$runtime"/modznet.[ch] "$runtime"/zeniba_ops.[ch] "$runtime"/zeniba_net_ops.[ch] \
    "$runtime"/zeniba_ipc_py.h "$runtime"/zeniba_op_open.h "$1/"
  cp -f "$root/firmware/net/net_abi.h" "$1/"
  chmod -R u+w "$1"
}
restore_runtime() { # file name
  cp -f "$runtime/$1" "$work/runtime/$1"
}
verify_runtime() {
  local f
  for f in znet_radio.c znet_radio.h modznet.c modznet.h zeniba_ops.c zeniba_ops.h \
    zeniba_net_ops.c zeniba_net_ops.h zeniba_ipc_py.h zeniba_op_open.h; do
    cmp -s "$runtime/$f" "$work/runtime/$f" || { echo "FAIL runtime $f differs from the original"; status=1; }
  done
  cmp -s "$root/firmware/net/net_abi.h" "$work/runtime/net_abi.h" || { echo "FAIL runtime net_abi.h differs from the original"; status=1; }
}

status=0
runtime_copy "$work/runtime"
build "$work/runtime" "$work/rules/libradio.a"
echo "ok   unix port built"

run_test() { # output file
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 600 "$exe" "$here/test_radio.py" > "$1" 2>&1
}
rc=0
run_test "$work/test-log" || rc=$?
cat "$work/test-log"
if [ "$rc" -ne 0 ]; then echo "FAIL test run (exit $rc)"; exit 1; fi
echo "ok   test run (status 0)"

for m in $(seq 1 "${#mutants[@]}"); do
  IFS='|' read -r file expect edit <<< "${mutants[m-1]}"
  lib=$work/rules/libradio.a
  if [ "$file" = radio_bridge.rs ]; then
    cp "$here/radio_bridge.rs" "$work/bridge$m.rs"
    chmod u+w "$work/bridge$m.rs"
    perl -0pi -e "$edit" "$work/bridge$m.rs"
    if cmp -s "$here/radio_bridge.rs" "$work/bridge$m.rs"; then echo "FAIL mutant $m did not apply"; status=1; continue; fi
    rules "$work/rules$m" "$rs" "$work/bridge$m.rs"
    lib=$work/rules$m/libradio.a
    rm -f "$exe"
    if ! build "$work/runtime" "$lib"; then echo "FAIL mutant $m does not build"; status=1; continue; fi
  elif [ "$file" = mode.rs ] || [ "$file" = claim.rs ]; then
    mkdir -p "$work/rs$m"
    cp "$rs"/*.rs "$work/rs$m/"
    chmod -R u+w "$work/rs$m"
    perl -0pi -e "$edit" "$work/rs$m/$file"
    if cmp -s "$rs/$file" "$work/rs$m/$file"; then echo "FAIL mutant $m did not apply"; status=1; continue; fi
    rules "$work/rules$m" "$work/rs$m"
    lib=$work/rules$m/libradio.a
    rm -f "$exe"
    if ! build "$work/runtime" "$lib"; then echo "FAIL mutant $m does not build"; status=1; continue; fi
  else
    # C mutants are planted in the ONE stable runtime directory in place,
    # rebuilt, run, and the original file is always restored afterwards.
    cp -f "$runtime/$file" "$work/runtime/$file"
    perl -0pi -e "$edit" "$work/runtime/$file"
    if cmp -s "$runtime/$file" "$work/runtime/$file"; then
      restore_runtime "$file"
      echo "FAIL mutant $m did not apply"
      status=1
      continue
    fi
    if ! build "$work/runtime" "$lib"; then
      restore_runtime "$file"
      echo "FAIL mutant $m does not build"
      status=1
      continue
    fi
  fi
  rc=0
  run_test "$work/mutant$m.log" || rc=$?
  if [ "$file" = znet_radio.c ]; then restore_runtime "$file"; fi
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
  echo "radio binding host tests: ok"
fi
exit "$status"
