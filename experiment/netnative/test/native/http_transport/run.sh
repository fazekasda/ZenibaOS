#!/usr/bin/env bash
# CTF11: build and run the HTTP transport test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree>
#               <pinned lwIP source tree> <pinned cyw43-driver source tree>
#               <pinned Mbed TLS source tree> <work directory>
#
# Stages the firmware tree as the CTF image has it: the transport of
# experiment/netnative/ctf beside the runtime and ctf11-service-http.patch on
# the network service. Builds the Rust rules (with the HTTP server FFI), the
# pinned lwIP core and Mbed TLS, and the pinned MicroPython unix port (variant
# zeniba-nethttplwip, AddressSanitizer and UBSan) with that service, the HTTP
# server binding and the `_nsvctest` board fake. Runs test_http_transport.py
# against real TCP clients on the same lwIP stack, then once for each mutant
# below, which must fail. Writes only below the work directory.
set -euo pipefail

root=$1
mpy=$2
lwip=$3
cyw43=$4
mbed=$5
work=$6
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}
jobs=${JOBS:-4}
variant=zeniba-nethttplwip
host=$(rustc -vV | sed -n 's/^host: //p')
test -n "$host"
rustlib="$work/rust-target/$host/release/libzenibaos.a"
stage="$work/stage"

mkdir -p "$work"

# The CTF image's sources.
mkdir -p "$stage/experiment"
cp -R --no-preserve=mode "$root/firmware" "$stage/firmware"
cp -R --no-preserve=mode "$root/experiment/netnative" "$stage/experiment/netnative"
cp -R --no-preserve=mode "$root/experiment/launcher" "$stage/experiment/launcher"
cp "$root/experiment/netnative/ctf/"znet_http_lwip.[ch] "$stage/firmware/runtime/"
patch -s -p1 --fuzz=0 --no-backup-if-mismatch -d "$stage" \
  < "$root/experiment/netnative/patches/ctf11-service-http.patch"
echo "ok   sources staged"

export CARGO_HOME="$work/cargo-home"
CARGO_TARGET_DIR="$work/rust-target" cargo rustc --frozen --offline \
  --manifest-path "$stage/firmware/Cargo.toml" --target "$host" --release --lib \
  --features vm,net_native -- --cfg zeniba_net_service --cfg zeniba_http_server \
  > "$work/cargo.log" 2>&1 || { cat "$work/cargo.log"; exit 1; }
test -s "$rustlib"
echo "ok   rust rules library built"

cp -R --no-preserve=mode "$lwip" "$work/lwip"
patch -s -d "$work/lwip" -p1 < "$root/experiment/netnative/patches/lwip-dns-flush.patch"
san=(-O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all)
mkdir -p "$work/lwip-obj" "$work/mbedtls-obj"
n=0
for src in "$work"/lwip/src/core/*.c "$work"/lwip/src/core/ipv4/*.c; do
  "$cc" -std=gnu11 -w "${san[@]}" -I "$here/usermod" -I "$here/../service_host/usermod" \
    -I "$work/lwip/src/include" \
    -c "$src" -o "$work/lwip-obj/$(basename "$src" .c).o"
  n=$((n + 1))
done
test "$n" -gt 15
ar rcs "$work/liblwip.a" "$work/lwip-obj"/*.o
echo "ok   lwIP library built ($n files)"

i=0
for src in "$mbed"/library/*.c; do
  "$cc" -std=gnu11 -w "${san[@]}" -DMBEDTLS_CONFIG_FILE='"mbedtls_config_port.h"' \
    -I "$here/../tls_client/shim" -I "$mpy" -I "$mpy/ports/rp2/mbedtls" \
    -I "$mbed/include" -I "$mbed/library" \
    -c "$src" -o "$work/mbedtls-obj/$(basename "$src" .c).o" &
  i=$((i + 1))
  if [ $((i % jobs)) -eq 0 ]; then wait; fi
done
wait
test "$(find "$work/mbedtls-obj" -name '*.o' -size +0 | wc -l)" -eq "$i"
ar rcs "$work/libmbedtls.a" "$work/mbedtls-obj"/*.o
echo "ok   Mbed TLS library built"

cp -R --no-preserve=mode "$mpy" "$work/mp"
cp -R "$here/unix-variant" "$work/mp/ports/unix/variants/$variant"
build="$work/mp/ports/unix/build-$variant"

# build <log>: the qstr outputs are regenerated from all sources, as in the
# service workflow test.
build() {
  rm -f "$build"/genhdr/qstr.i.last "$build"/genhdr/*.split
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant \
    USER_C_MODULES="$here/usermod" \
    ZSVC_ROOT="$stage" \
    ZSVC_CYW43_DIR="$cyw43" \
    ZSVC_LWIP_DIR="$work/lwip" \
    ZSVC_MPY="$work/mp" \
    ZSVC_MBED="$mbed" \
    ZSVC_LWIP_LIB="$work/liblwip.a" \
    ZSVC_MBED_LIB="$work/libmbedtls.a" \
    ZSVC_RUST_LIB="$rustlib" \
    > "$1" 2>&1 || { cat "$1"; exit 1; }
}

run() {
  ASAN_OPTIONS=detect_leaks=0:exitcode=1 UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
    timeout -k 5 300 "$build/micropython" -X heapsize=32M "$here/test_http_transport.py" \
    > "$1" 2>&1
}

build "$work/build.log"
echo "ok   unix port built"
rc=0
run "$work/test.log" || rc=$?
cat "$work/test.log"
if [ "$rc" -ne 0 ]; then
  echo "FAIL test run (exit $rc)"
  exit 1
fi
echo "ok   test run (status 0)"
if [ -n "${NO_MUTANTS:-}" ]; then exit 0; fi

# mutant <name> <file> <sed expression> <first failing check>
mutant() {
  local file="$stage/firmware/runtime/$2"
  cp "$file" "$work/original"
  sed -i "$3" "$file"
  if cmp -s "$file" "$work/original"; then
    echo "FAIL mutant $1 changed nothing"
    exit 1
  fi
  build "$work/build-$1.log"
  if run "$work/test-$1.log"; then
    echo "FAIL mutant $1 passed"
    exit 1
  fi
  if [ "$(grep -m1 '^FAIL ' "$work/test-$1.log")" != "FAIL $4" ]; then
    echo "FAIL mutant $1 failed for another reason"
    cat "$work/test-$1.log"
    exit 1
  fi
  cp "$work/original" "$file"
  touch "$file"
  echo "ok   mutant $1 caught"
}

t=znet_http_lwip.c
s=zeniba_net_service.c
mutant unbound $t 's|^    znht_bind(&transport, NULL);$|    znht_bind(T.running ? NULL : \&transport, NULL);|' \
  'no address yet: http_listen raises EIO'
mutant unstepped $s 's|^    znhl_step(now);$||' \
  'the server closes after its reply'
mutant leakedconn $t '/^static void t_close/,/^}/s|^    c->token = 0;$||' \
  'four durable clients and one more are served'
mutant sendblock $t '/^static int32_t t_send/,/^}/s|ZNHT_T_WOULD_BLOCK|ZNHT_T_IO|' \
  'all 30,000 bytes arrive once the client reads'
mutant wrongcore $t 's|ZNHL_CORE() == 0|ZNHL_CORE() >= 0|' \
  'core 0 opens the listener for core 1'
mutant unwithdrawn $t 's|^            move(POSTED, IDLE)) {$|            true) {|' \
  'the withdrawn request is never run'
mutant leakedlistener $t '/^static void serve_mailbox/,/^}/s|^            t_listen_close(NULL, listener);$|            (void)listener;|' \
  'core 0 closes it'
mutant ownerstop $s 's|^    znht_owner_stopped(.*$||' \
  'a stopped instance loses its server, the other keeps its own'
mutant oldepoch $t 's|^    T.stats.ended += .*$||' \
  'both listeners end with the link'
mutant unstopped $s 's|^    znhl_stop(mp_hal_ticks_ms());$||' \
  'shutdown closes the server and its socket'
mutant unlocked $t '/^static int32_t t_accept/,/^}/s|^    CYW43_THREAD_E.*$||' \
  'every lwIP call held the port lock'
echo "http transport mutants: ok"
