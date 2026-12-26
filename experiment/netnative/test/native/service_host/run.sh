#!/usr/bin/env bash
# N45: build and run the production native network service host test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree>
#               <pinned lwIP source tree> <pinned cyw43-driver source tree>
#               <pinned Mbed TLS source tree> <work directory> [mode]
#
# Builds the pinned lwIP core (with the N23 DNS flush patch), the pinned Mbed
# TLS with MicroPython's rp2 configuration, and the production Rust network
# rules as a host static library with --features net_native and the
# zeniba_net_service cfg. Then builds the pinned MicroPython unix port
# (variant zeniba-netsvc, AddressSanitizer and UBSan) with the production
# service, its runtime bindings and leaves, the N18 profile adapter, and the
# `_nsvctest` board fake, and runs test_service_host.py against the generated
# N36/N40 certificate fixtures and test_shutdown_join.py. Before that it
# builds and runs the watchdog cover's own test (../shutdown_cover) against
# the production zeniba_net_cover.c. Writes only below the work directory.
#
# With a mutant name as the mode, the first build is reused: the caller has
# already changed a production source in <repository root>, make rebuilds
# the port incrementally and test_shutdown_join.py runs again, or
# test_service_host.py for a mutant whose name starts with "scan", with its
# exit status returned to the caller (the mutant is expected to fail).
set -euo pipefail

root=$1
mpy=$2
lwip=$3
cyw43=$4
mbed=$5
work=$6
mode=${7:-normal}
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}
jobs=${JOBS:-4}
variant=zeniba-netsvc
host=$(rustc -vV | sed -n 's/^host: //p')
test -n "$host"
rustlib="$work/rust-target/$host/release/libzenibaos.a"

mkdir -p "$work"

if [ "$mode" = normal ]; then

# The watchdog cover on its fake registers.
cover="$here/../shutdown_cover"
"$cc" -std=gnu11 -O1 -g -Wall -Wextra -Werror -fsanitize=address,undefined -fno-sanitize-recover=all \
  -I "$cover/fakehw" -I "$root/firmware/runtime" \
  "$cover/test_cover.c" "$root/firmware/runtime/zeniba_net_cover.c" "$cover/fakehw/znc_fake_hw.c" \
  -o "$work/test_cover"
rc=0
ASAN_OPTIONS=detect_leaks=0 "$work/test_cover" > "$work/cover-log" 2>&1 || rc=$?
cat "$work/cover-log"
if [ "$rc" -ne 0 ]; then
  echo "FAIL shutdown cover test (exit $rc)"
  exit 1
fi
# Mutant: a spent watchdog (ENABLE with TIME 0, as a timer reset leaves it)
# counts as another watchdog again. Its log stays apart: a FAIL is expected.
sed 's|^        ctrl &= ~WATCHDOG_CTRL_ENABLE_BITS;$|        (void)0;|' \
  "$root/firmware/runtime/zeniba_net_cover.c" > "$work/cover-spent.c"
if cmp -s "$root/firmware/runtime/zeniba_net_cover.c" "$work/cover-spent.c"; then
  echo "FAIL cover mutant spent did not apply"
  exit 1
fi
"$cc" -std=gnu11 -O1 -g -Wall -Wextra -Werror -I "$cover/fakehw" -I "$root/firmware/runtime" \
  "$cover/test_cover.c" "$work/cover-spent.c" "$cover/fakehw/znc_fake_hw.c" -o "$work/test_cover_spent"
if "$work/test_cover_spent" > "$work/cover-spent-log" 2>&1; then
  cat "$work/cover-spent-log"
  echo "FAIL cover mutant spent was not caught"
  exit 1
fi
echo "ok   cover mutant spent caught by: $(grep -m1 '^FAIL ' "$work/cover-spent-log" | cut -c6-)"

# The N36/N40 certificate fixtures: ca.der is copied into the test volume.
PATH=$PATH bash "$here/../tls_client/gen.sh" "$work/fixtures"

# The Rust rules, with the production ffi module exported.
export CARGO_HOME="$work/cargo-home"
CARGO_TARGET_DIR="$work/rust-target" cargo rustc --frozen --offline \
  --manifest-path "$root/firmware/Cargo.toml" --target "$host" --release --lib \
  --features net_native -- --cfg zeniba_net_service \
  > "$work/cargo.log" 2>&1 || { cat "$work/cargo.log"; exit 1; }
test -s "$rustlib"
echo "ok   rust rules library built"

# lwIP with the N23 flush patch.
rm -rf "$work/lwip"
cp -R --no-preserve=mode "$lwip" "$work/lwip"
chmod -R u+w "$work/lwip"
patch -s -d "$work/lwip" -p1 < "$root/experiment/netnative/patches/lwip-dns-flush.patch"
grep -q '^dns_flush_all(void)$' "$work/lwip/src/core/dns.c"

san=(-O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all)
lwip_flags=(-std=gnu11 -w "${san[@]}" -I "$here/usermod" -I "$work/lwip/src/include")
mkdir -p "$work/lwip-obj"
mapfile -t lwip_srcs < <(find "$work/lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                         find "$work/lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort)
test "${#lwip_srcs[@]}" -gt 15
n=0
for src in "${lwip_srcs[@]}"; do
  "$cc" "${lwip_flags[@]}" -c "$src" -o "$work/lwip-obj/$(basename "$src" .c).o"
  n=$((n + 1))
done
ar rcs "$work/liblwip.a" "$work/lwip-obj"/*.o
echo "ok   lwIP library built ($n files)"

# Mbed TLS with the pinned rp2 configuration, unchanged.
mbed_flags=(-std=gnu11 -w "${san[@]}" -DMBEDTLS_CONFIG_FILE='"mbedtls_config_port.h"'
            -I "$here/../tls_client/shim" -I "$mpy" -I "$mpy/ports/rp2/mbedtls"
            -I "$mbed/include" -I "$mbed/library")
mkdir -p "$work/mbedtls-obj"
find "$mbed/library" -maxdepth 1 -name '*.c' | sort > "$work/mbedtls-sources"
test "$(wc -l < "$work/mbedtls-sources")" -gt 80
i=0
while read -r src; do
  "$cc" "${mbed_flags[@]}" -c "$src" -o "$work/mbedtls-obj/$(basename "$src" .c).o" &
  i=$((i + 1))
  if [ $((i % jobs)) -eq 0 ]; then wait; fi
done < "$work/mbedtls-sources"
wait
while read -r src; do
  test -s "$work/mbedtls-obj/$(basename "$src" .c).o" ||
    "$cc" "${mbed_flags[@]}" -c "$src" -o "$work/mbedtls-obj/$(basename "$src" .c).o"
done < "$work/mbedtls-sources"
ar rcs "$work/libmbedtls.a" "$work/mbedtls-obj"/*.o
echo "ok   Mbed TLS library built"

# The pinned MicroPython unix port with the production service and fake board.
cp -R --no-preserve=mode "$mpy" "$work/mp"
cp -R "$here/unix-variant" "$work/mp/ports/unix/variants/$variant"

else

test -d "$work/mp/ports/unix"
test -s "$rustlib"
# A rebuild after a mutant source edit otherwise leaves a partial qstr scan
# that only covers the changed file; regenerate the qstr outputs from all
# sources (as service_workflow/run.sh does).
rm -f "$work/mp/ports/unix/build-$variant/genhdr/qstr.i.last" \
  "$work/mp/ports/unix/build-$variant/genhdr/qstr.split" \
  "$work/mp/ports/unix/build-$variant/genhdr/moduledefs.split" \
  "$work/mp/ports/unix/build-$variant/genhdr/root_pointers.split" \
  "$work/mp/ports/unix/build-$variant/genhdr/compressed.split"

fi

make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant \
  USER_C_MODULES="$here/usermod" \
  ZSVC_ROOT="$root" \
  ZSVC_CYW43_DIR="$cyw43" \
  ZSVC_LWIP_DIR="$work/lwip" \
  ZSVC_MPY="$work/mp" \
  ZSVC_MBED="$mbed" \
  ZSVC_LWIP_LIB="$work/liblwip.a" \
  ZSVC_MBED_LIB="$work/libmbedtls.a" \
  ZSVC_RUST_LIB="$rustlib" \
  >> "$work/build-$mode.log" 2>&1 || { cat "$work/build-$mode.log"; exit 1; }
exe="$work/mp/ports/unix/build-$variant/micropython"
test -x "$exe"

run_join() { # log file
  ASAN_OPTIONS=detect_leaks=0:exitcode=1 UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
    MICROPYPATH= timeout -k 5 120 "$exe" "$here/test_shutdown_join.py" > "$1" 2>&1
}

run_host() { # log file
  ASAN_OPTIONS=detect_leaks=0:exitcode=1 UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
    MICROPYPATH= timeout -k 5 300 "$exe" "$here/test_service_host.py" "$work/fixtures" > "$1" 2>&1
}

if [ "$mode" != normal ]; then
  echo "ok   unix port rebuilt for mutant $mode"
  rc=0
  case $mode in
    scan*) run_host "$work/join-$mode.log" || rc=$? ;;
    *) run_join "$work/join-$mode.log" || rc=$? ;;
  esac
  cat "$work/join-$mode.log"
  exit "$rc"
fi
echo "ok   unix port built"

rc=0
run_host "$work/test-log" || rc=$?
cat "$work/test-log"
if [ "$rc" -ne 0 ]; then
  echo "FAIL test run (exit $rc)"
  exit 1
fi
echo "ok   test run (status 0)"

rc=0
run_join "$work/join-log" || rc=$?
cat "$work/join-log"
if [ "$rc" -ne 0 ]; then
  echo "FAIL shutdown during join (exit $rc)"
  exit 1
fi
echo "ok   shutdown during join (status 0)"
