#!/usr/bin/env bash
# N80: build and run the native owner lifecycle host test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree> <work directory>
#
# Needs rustc, make, perl and a C compiler on PATH. Builds the real claim.rs,
# mode.rs and scan.rs as one static library through the radio bridge of N52
# (test/native/radio/radio_bridge.rs, read unchanged), builds the pinned
# MicroPython unix port (variant zeniba-netlifecycle, AddressSanitizer and
# UBSan) with znet_radio.c, modznet.c, zeniba_ops.c, zeniba_net_ops.c and the
# `_znrtest` binding copied from the N52 usermod plus soft_reset(), then runs
# test_lifecycle.py on it. Then plants each mutant below, in a stable copy of
# the runtime, the Rust rules or the test binding, rebuilds what changed,
# restores the original and requires the named case to fail. Writes only
# below the work directory.
set -euo pipefail

root=$1
mpy=$2
work=$3
here=$(cd "$(dirname "$0")" && pwd)
radio=$here/../radio
rs=$root/firmware/src/net
runtime=$root/firmware/runtime
net=$root/firmware/net
variant=zeniba-netlifecycle
jobs=${JOBS:-4}

# Each mutant: the file, the case that must catch it, then a perl substitution
# on the copy. Every mutant must apply and fail the named case.
mutants=(
  # The native owner-stop hook (the Processes stop path) does not reach the service.
  'znet_radio.c|walkup_stop_releases_and_rejoins|s/        service->owner_stopped\(service_ctx, slot, generation\);/        (void)0;/'
  # The forced stop of a handoff does not reach the service.
  'znet_radio.c|usb_handoff_offline|s/        service->force_stop\(service_ctx, cause\);/        (void)cause;/'
  # A new VM does not reset the service, so the old claim survives.
  'znet_radio.c|stale_callback_after_reset|s/        service->reset\(service_ctx\);/        (void)0;/'
  # A failed cleanup on an owner stop does not ask for the reboot.
  'znet_radio.c|failed_cleanup_on_stop_reboots|s/    znr_port_reboot\(\);/    ;/'
  # Any stop of a slot releases the grant of another generation of that slot.
  'claim.rs|stale_generation_stop_ignored|s/    pub fn release_owner\(&mut self, owner: Owner\) -> Option<Released> \{\n        self\.release\(owner\)\.ok\(\)/    pub fn release_owner(&mut self, owner: Owner) -> Option<Released> {\n        let owner = match self.held { Some(h) => Owner { generation: h.grant.owner.generation, ..owner }, None => owner };\n        self.release(owner).ok()/'
  # A worker never releases the radio when its stop arrives: only the foreground slot does.
  'claim.rs|owned_worker_stop|s/    pub fn release_owner\(&mut self, owner: Owner\) -> Option<Released> \{\n        self\.release\(owner\)\.ok\(\)/    pub fn release_owner(&mut self, owner: Owner) -> Option<Released> {\n        if owner.slot != 0 {\n            return None;\n        }\n        self.release(owner).ok()/'
  # Another slot's instance stopping releases the radio, though it holds nothing.
  'claim.rs|home_hold_keeps_claim|s/    pub fn release_owner\(&mut self, owner: Owner\) -> Option<Released> \{\n        self\.release\(owner\)\.ok\(\)/    pub fn release_owner(&mut self, owner: Owner) -> Option<Released> {\n        match self.held {\n            Some(h) if h.grant.owner.slot != owner.slot => self.release(h.grant.owner).ok(),\n            _ => self.release(owner).ok(),\n        }/'
  # A forced stop of a settled station does not start its switch, so the
  # handoff never reaches offline. The usb case forces during a rejoin, which
  # takes another branch; the wake case forces a settled link and must catch it.
  'mode.rs|wake_rejoins_saved_selection|s/                    \/\/ System priority does not wait for a scan to drain.\n                    self\.advance\(now\)/                    \/\/ System priority does not wait for a scan to drain.\n                    Action::None/'
  # A disruptive change under traffic is allowed without a takeover grant.
  'claim.rs|forced_switch_by_takeover|s/        if disruptive && !held\.grant\.takeover \{/        if false {/'
  # A released claim never rejoins the saved selection.
  'mode.rs|walkup_stop_releases_and_rejoins|s/        let goal = if probe\.saved \{\n            Target::Station/        let goal = if false {\n            Target::Station/'
  # The test binding does not end the operations of the old VM.
  'znrtest.c|stale_callback_after_reset|s/    \(void\)zo_shutdown\(\);\n    znr_reset\(\);/    znr_reset();/'
)

mkdir -p "$work"

rules() { # output dir, directory with the Rust sources, bridge file
  rm -rf "$1"
  mkdir -p "$1/net"
  cp "${3:-$radio/radio_bridge.rs}" "$1/radio_bridge.rs"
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

# The test binding is copied so a mutant can edit it without touching the
# repository. Its makefile finds the runtime and net headers through the
# variables below, not through its own location.
rm -rf "$work/usermod"
mkdir -p "$work/usermod"
cp -R "$here/usermod/." "$work/usermod/"
chmod -R u+w "$work/usermod"

stable_runtime() { # stable directory: the N52 runtime files, unchanged
  mkdir -p "$1"
  cp -f "$runtime"/znet_radio.[ch] "$runtime"/modznet.[ch] "$runtime"/zeniba_ops.[ch] \
    "$runtime"/zeniba_net_ops.[ch] "$runtime"/zeniba_ipc_py.h "$runtime"/zeniba_op_open.h "$1/"
  cp -f "$net/net_abi.h" "$1/"
  chmod -R u+w "$1"
}
stable_runtime "$work/runtime"

build() { # runtime directory, bridge library
  # Delete qstr.i.last so make preprocesses all sources; the incremental
  # one-source path trips makeqstrdefs.py when a header comes first.
  rm -f "$work/mp/ports/unix/build-$variant/genhdr/qstr.i.last"
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant \
    USER_C_MODULES="$work/usermod" ZENIBA_RADIO_LIB="$2" \
    ZENIBA_RUNTIME_DIR="$1" ZENIBA_NET_DIR="$net" \
    >> "$work/build-log" 2>&1 || { cat "$work/build-log"; return 1; }
}
exe=$work/mp/ports/unix/build-$variant/micropython

restore_runtime() { # file name
  cp -f "$runtime/$1" "$work/runtime/$1"
}

status=0
build "$work/runtime" "$work/rules/libradio.a"
echo "ok   unix port built"

run_test() { # output file
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 600 "$exe" "$here/test_lifecycle.py" > "$1" 2>&1
}
rc=0
run_test "$work/test-log" || rc=$?
cat "$work/test-log"
if [ "$rc" -ne 0 ]; then echo "FAIL test run (exit $rc)"; exit 1; fi
echo "ok   test run (status 0)"

for m in $(seq 1 "${#mutants[@]}"); do
  IFS='|' read -r file expect edit <<< "${mutants[m-1]}"
  lib=$work/rules/libradio.a
  if [ "$file" = claim.rs ] || [ "$file" = mode.rs ]; then
    mkdir -p "$work/rs$m"
    cp "$rs"/*.rs "$work/rs$m/"
    chmod -R u+w "$work/rs$m"
    perl -0pi -e "$edit" "$work/rs$m/$file"
    if cmp -s "$rs/$file" "$work/rs$m/$file"; then echo "FAIL mutant $m did not apply"; status=1; continue; fi
    rules "$work/rules$m" "$work/rs$m"
    lib=$work/rules$m/libradio.a
    rm -f "$exe"
    if ! build "$work/runtime" "$lib"; then echo "FAIL mutant $m does not build"; status=1; continue; fi
  elif [ "$file" = znrtest.c ]; then
    cp -f "$here/usermod/znrtest.c" "$work/usermod/znrtest.c"
    perl -0pi -e "$edit" "$work/usermod/znrtest.c"
    if cmp -s "$here/usermod/znrtest.c" "$work/usermod/znrtest.c"; then
      cp -f "$here/usermod/znrtest.c" "$work/usermod/znrtest.c"
      echo "FAIL mutant $m did not apply"; status=1; continue
    fi
    if ! build "$work/runtime" "$lib"; then
      cp -f "$here/usermod/znrtest.c" "$work/usermod/znrtest.c"
      echo "FAIL mutant $m does not build"; status=1; continue
    fi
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
  # Restore the original sources and rebuild the unchanged port before the next mutant.
  if [ "$file" = znrtest.c ]; then cp -f "$here/usermod/znrtest.c" "$work/usermod/znrtest.c"; fi
  if [ "$file" = znet_radio.c ]; then restore_runtime "$file"; fi
  if [ "$rc" -eq 0 ]; then
    echo "FAIL mutant $m was not caught"; status=1
  elif grep -q "^FAIL $expect\$" "$work/mutant$m.log"; then
    echo "ok   mutant $m caught by: $expect"
  else
    grep -A3 '^FAIL' "$work/mutant$m.log" || tail -n 20 "$work/mutant$m.log"
    echo "FAIL mutant $m failed elsewhere (exit $rc)"; status=1
  fi
  # The next mutant starts from the original binary again.
  rm -f "$exe"
  build "$work/runtime" "$work/rules/libradio.a" || { echo "FAIL port does not rebuild after mutant $m"; status=1; break; }
done

for f in znet_radio.c modznet.c zeniba_ops.c zeniba_net_ops.c; do
  cmp -s "$runtime/$f" "$work/runtime/$f" || { echo "FAIL runtime $f differs from the original"; status=1; }
done
cmp -s "$here/usermod/znrtest.c" "$work/usermod/znrtest.c" || { echo "FAIL test binding differs from the original"; status=1; }

if [ "$status" -eq 0 ]; then
  echo "lifecycle host tests: ok"
fi
exit "$status"
