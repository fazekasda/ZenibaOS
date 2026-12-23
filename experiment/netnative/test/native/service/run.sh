#!/usr/bin/env bash
# N45: build and run the native service restart host test.
#
# usage: run.sh <repository root> <work directory>
#
# Builds the production zeniba_net_service.c (included by the harness),
# modznet.c and the Rust station machine and C ABI layer, with fake headers
# and stubs for the hardware and network leaves. Stops a started service,
# starts the next one in the same VM and requires the published interface
# epoch and sequence to be strictly newer. Then reverts start_service() to
# seeding 1, 1 in a copy of the production file and requires the test to
# fail. Writes only below the work directory.
set -euo pipefail

root=$1
work=$2
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}

mkdir -p "$work"
rs="$work/rules"
mkdir -p "$rs/net/ffi"
cp "$here/station_bridge.rs" "$rs/"
cp "$root/firmware/src/net/abi.rs" "$root/firmware/src/net/station.rs" "$rs/net/"
cp "$root/firmware/src/net/ffi/sync.rs" "$root/firmware/src/net/ffi/station.rs" "$rs/net/ffi/"
rustc --edition 2024 --crate-type staticlib -C panic=abort -O \
  -o "$rs/libstation.a" "$rs/station_bridge.rs" > "$work/rustc.log" 2>&1 || { cat "$work/rustc.log"; exit 1; }

common=(-std=gnu11 -O1 -g -ffunction-sections -fdata-sections
        -fsanitize=address,undefined -fno-sanitize-recover=all
        -I "$here/include" -I "$root/firmware" -I "$root/firmware/runtime" -I "$root/firmware/net")

# modznet.c, the leaf stubs and the shutdown cover (on its fake watchdog
# registers) do not depend on the service source.
"$cc" "${common[@]}" -c "$root/firmware/runtime/modznet.c" -o "$work/modznet.o"
"$cc" "${common[@]}" -c "$here/stubs.c" -o "$work/stubs.o"
fakehw="$root/experiment/netnative/test/native/shutdown_cover/fakehw"
"$cc" "${common[@]}" -I "$fakehw" -c "$root/firmware/runtime/zeniba_net_cover.c" -o "$work/cover.o"
"$cc" "${common[@]}" -I "$fakehw" -c "$fakehw/znc_fake_hw.c" -o "$work/fakehw.o"

build() { # output binary, directory holding runtime/zeniba_net_service.c
  local out=$1 dir=$2
  "$cc" "${common[@]}" -DZNS_SERVICE_SOURCE="\"$dir/runtime/zeniba_net_service.c\"" \
    -c "$here/test_service.c" -o "$dir/test_service.o"
  "$cc" -fsanitize=address,undefined -Wl,--gc-sections -o "$out" \
    "$dir/test_service.o" "$work/modznet.o" "$work/stubs.o" "$work/cover.o" "$work/fakehw.o" \
    "$rs/libstation.a" \
    -lpthread -ldl -lm
}

prepare() { # directory, service source
  local dir=$1 svc=$2
  mkdir -p "$dir/runtime"
  cp "$svc" "$dir/runtime/zeniba_net_service.c"
  ln -s "$root/firmware/net" "$dir/net"
}

status=0
prepare "$work/normal" "$root/firmware/runtime/zeniba_net_service.c"
build "$work/normal/test_service" "$work/normal"
if ASAN_OPTIONS=detect_leaks=0 "$work/normal/test_service" > "$work/normal.log" 2>&1; then
  cat "$work/normal.log"
  grep -qx 'case_service_restart: ok (10 checks)' "$work/normal.log"
  grep -qE '^case_radio_recovery: ok \([0-9]+ checks\)$' "$work/normal.log"
  grep -qE '^case_resumable_shutdown: ok \([0-9]+ checks\)$' "$work/normal.log"
  echo "ok   service restart test (status 0)"
else
  cat "$work/normal.log"
  echo "FAIL service restart test"
  exit 1
fi

# Mutant: start_service no longer resumes the last published values and
# seeds 1, 1 as the held N45 head did. The same test must fail.
prepare "$work/mutant" "$root/firmware/runtime/zeniba_net_service.c"
sed -z -i 's|    zn_link_snapshot_t last_pub = {0};\n    bool have_pub = znb_last(&last_pub);\n    znx_station_resume(mp_hal_ticks_ms(), have_pub ? 1 : 0, last_pub.interface_epoch,\n        last_pub.sequence);|    znx_station_reset(mp_hal_ticks_ms(), 1, 1);|' \
  "$work/mutant/runtime/zeniba_net_service.c"
if cmp -s "$work/normal/runtime/zeniba_net_service.c" "$work/mutant/runtime/zeniba_net_service.c"; then
  echo "FAIL mutant did not apply"
  status=1
else
  build "$work/mutant/test_service" "$work/mutant"
  rc=0
  ASAN_OPTIONS=detect_leaks=0 "$work/mutant/test_service" > "$work/mutant.log" 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    cat "$work/mutant.log"
    echo "FAIL mutant seeding 1, 1 was not caught"
    status=1
  elif grep -qE '^FAIL (epoch|sequence) strictly newer after restart$' "$work/mutant.log"; then
    echo "ok   mutant seeding 1, 1 caught by: service_restart"
  else
    cat "$work/mutant.log"
    echo "FAIL mutant failed elsewhere (exit $rc)"
    status=1
  fi
fi


# Mutant (K06): the stop leaves the closed connections to lwIP, although no
# poll comes any more to end them at their deadline.
prepare "$work/nocut" "$root/firmware/runtime/zeniba_net_service.c"
sed -i 's|^\( *\)zn_tcp_close_cut(&S\.cl);$|\1(void)0;|' "$work/nocut/runtime/zeniba_net_service.c"
if cmp -s "$work/normal/runtime/zeniba_net_service.c" "$work/nocut/runtime/zeniba_net_service.c"; then
  echo "FAIL mutant did not apply"
  status=1
else
  build "$work/nocut/test_service" "$work/nocut"
  rc=0
  ASAN_OPTIONS=detect_leaks=0 "$work/nocut/test_service" > "$work/nocut.log" 2>&1 || rc=$?
  if [ "$rc" -ne 0 ] && grep -qx 'FAIL stop cuts the closed connections' "$work/nocut.log"; then
    echo "ok   mutant without the stop cut caught by: service_restart"
  else
    cat "$work/nocut.log"
    echo "FAIL mutant without the stop cut (exit $rc)"
    status=1
  fi
fi

# Mutant (K08): a silent radio is reported but not powered off.
prepare "$work/nopower" "$root/firmware/runtime/zeniba_net_service.c"
sed -i 's|^        zn_station_power_off(&S\.st);$|        (void)0;|' "$work/nopower/runtime/zeniba_net_service.c"
if cmp -s "$work/normal/runtime/zeniba_net_service.c" "$work/nopower/runtime/zeniba_net_service.c"; then
  echo "FAIL mutant did not apply"
  status=1
else
  build "$work/nopower/test_service" "$work/nopower"
  rc=0
  ASAN_OPTIONS=detect_leaks=0 "$work/nopower/test_service" > "$work/nopower.log" 2>&1 || rc=$?
  if [ "$rc" -ne 0 ] && grep -qx 'FAIL radio powered off once' "$work/nopower.log"; then
    echo "ok   mutant without the power off caught by: radio_recovery"
  else
    cat "$work/nopower.log"
    echo "FAIL mutant without the power off (exit $rc)"
    status=1
  fi
fi

# Mutant (K09): a shutdown that raised is taken for a finished one.
prepare "$work/noresume" "$root/firmware/runtime/zeniba_net_service.c"
sed -i 's|^    S\.stopping = true;$|    S.stopping = true;\n    S.running = false;|' "$work/noresume/runtime/zeniba_net_service.c"
if cmp -s "$work/normal/runtime/zeniba_net_service.c" "$work/noresume/runtime/zeniba_net_service.c"; then
  echo "FAIL mutant did not apply"
  status=1
else
  build "$work/noresume/test_service" "$work/noresume"
  rc=0
  ASAN_OPTIONS=detect_leaks=0 "$work/noresume/test_service" > "$work/noresume.log" 2>&1 || rc=$?
  if [ "$rc" -ne 0 ] && grep -qx 'FAIL not finished' "$work/noresume.log"; then
    echo "ok   mutant without the resume caught by: resumable_shutdown"
  else
    cat "$work/noresume.log"
    echo "FAIL mutant without the resume (exit $rc)"
    status=1
  fi
fi

# K06: a pool that does not hold what the receive table may keep does not
# compile. MicroPython's lwIP has 16 buffers without the image's rule.
if "$cc" "${common[@]}" -DPBUF_POOL_SIZE=16 \
     -DZNS_SERVICE_SOURCE="\"$work/normal/runtime/zeniba_net_service.c\"" \
     -c "$here/test_service.c" -o "$work/small.o" > "$work/small.log" 2>&1; then
  echo "FAIL a pool of 16 compiled"
  status=1
elif grep -q 'the pool holds what the receive table may keep' "$work/small.log"; then
  echo "ok   a pool of 16 does not compile"
else
  cat "$work/small.log"
  echo "FAIL a pool of 16 failed for another reason"
  status=1
fi

if [ "$status" -eq 0 ]; then
  echo "service restart host tests: ok"
fi
exit "$status"
