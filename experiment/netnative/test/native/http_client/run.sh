#!/usr/bin/env bash
# N64: build and run the HTTP client binding host test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree>
#               <pinned lwIP source tree> <pinned Mbed TLS source tree>
#               <work directory>
#
# Needs rustc, openssl, make and a C compiler on PATH. Generates the N36
# certificate fixtures, builds a Rust static library from the production
# request/response serializer and parser through a test-only bridge, builds
# the pinned lwIP core and Mbed TLS with MicroPython's rp2 configuration, then
# builds the pinned MicroPython unix port (variant zeniba-nethttp,
# AddressSanitizer and UBSan) with znet_http_client.c, modznet.c and the
# `_zhtest` usermod that supplies a real plain HTTP and verified TLS server
# and the znh_service_t transport. Runs test_http_client.py, then plants each
# mutant below and requires the named case to fail it. Writes only below the
# work directory.
set -euo pipefail

root=$1
mpy=$2
lwip=$3
mbed=$4
work=$5
here=$(cd "$(dirname "$0")" && pwd)
n36=$here/../tls_client
net=$root/firmware/net
rs=$root/firmware/src/net
runtime=$root/firmware/runtime
opts=$root/experiment/netnative/test/lwip/include
cc=${CC:-cc}
jobs=${JOBS:-4}

# Each mutant: file|case that must fail first|sed expression. Files are
# znet_http_client.c (C binding) or http.rs (Rust FFI).
mutants=(
  "znet_http_client.c|plain_get|s/raise_errno(MP_EAGAIN);/return mp_const_none;/"
  "znet_http_client.c|timeout|s/>= (int32_t)r->timeout_ms/>= 1000000000/"
  "znet_http_client.c|cancel_mid_download|s/^    r->cancelled = true;$/    r->cancelled = false;/"
  "znet_http_client.c|close_delimited|s/znx_http_parser_eof((uint32_t)r->parser, clean)/znx_http_parser_eof((uint32_t)r->parser, 0)/"
  "znet_http_client.c|partial_upload_writer|s/^    r->body_len = body_len;$/    r->body_len = 0;/"
  "request.rs|headers_validation|s/^            check_name(name)?;$/            let _ = name;/"
  "znet_http_client.c|upload_writer_errors|s/if (cb.len < (size_t)n)/if (0)/"
  "znet_http_client.c|plain_get|s/chdrs\[i\].value_len = (uint32_t)vl;/chdrs[i].value_len = 0;/"
  "znet_http_client.c|head_then_bad_body_same_packet|s/^    if (!r->head_ready) {$/    if (1) {/"
  "znet_http_client.c|http_reset_releases_parsers|s/^static void release_all_requests(void) {$/static void release_all_requests(void) { return;/"
)

mkdir -p "$work"
PATH=$PATH bash "$n36/gen.sh" "$work/fixtures"

san=(-O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all)

# The Rust serializer/parser static library.
rules() { # output dir, http.rs source
  rm -rf "$1"
  mkdir -p "$1/net/http" "$1/net/ffi"
  cp "$here/http_bridge.rs" "$1/"
  cp "$rs/http/body.rs" "$rs/http/head.rs" "$rs/http/request.rs" "$rs/http/response.rs" \
    "$1/net/http/"
  cp "$rs/ffi/sync.rs" "$1/net/ffi/sync.rs"
  cp "$2" "$1/net/ffi/http.rs"
  chmod -R u+w "$1"
  rustc --edition 2024 --crate-type staticlib -C panic=abort -O \
    -o "$1/libhttp.a" "$1/http_bridge.rs"
}
rules "$work/rules" "$rs/ffi/http.rs"
echo "ok   rust bridge library built"

# The pure functions of trust.c (N34), as the N36 and N40 runs cut them.
trust="$work/trust_pure.c"
{
  echo '#include <string.h>'
  echo '#include "trust.h"'
  echo 'uint32_t zpv_generation(void);'
  echo 'int zpv_attached(void);'
  sed -n '/^zt_result_t zt_current(/,/^void zt_clear(/p' "$net/trust.c" | sed '$d'
  sed -n '/^zt_result_t zt_clock_check(/,$p' "$net/trust.c"
} > "$trust"
grep -q '^zt_result_t zt_clock_check(' "$trust"
grep -q '^zt_form_t zt_form_of(' "$trust"
grep -q '^zt_result_t zt_der_shape(' "$trust"

# lwIP core with the N07 host options.
lwip_srcs=()
mapfile -t lwip_srcs < <(find "$lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                         find "$lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort)
test "${#lwip_srcs[@]}" -gt 15
lwip_flags=(-std=gnu11 -w "${san[@]}" -I "$opts" -I "$lwip/src/include")
mkdir -p "$work/lwip-obj"
n=0
for src in "${lwip_srcs[@]}"; do
  "$cc" "${lwip_flags[@]}" -c "$src" -o "$work/lwip-obj/$(basename "$src" .c).o"
  n=$((n + 1))
done
ar rcs "$work/liblwip.a" "$work/lwip-obj"/*.o
echo "ok   lwIP library built ($n files)"

# Mbed TLS with the pinned rp2 configuration, unchanged.
mbed_flags=(-std=gnu11 -w "${san[@]}" -DMBEDTLS_CONFIG_FILE='"mbedtls_config_port.h"'
            -I "$n36/shim" -I "$mpy" -I "$mpy/ports/rp2/mbedtls"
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

runtime_copy() {
  rm -rf "$work/runtime"
  mkdir -p "$work/runtime"
  cp "$runtime"/znet_http_client.[ch] "$runtime"/modznet.[ch] "$runtime"/zeniba_ops.[ch] \
    "$runtime"/zeniba_net_ops.[ch] "$runtime"/zeniba_ipc_py.h "$work/runtime/"
  chmod -R u+w "$work/runtime"
}
runtime_copy

cp -R --no-preserve=mode "$mpy" "$work/mp"
variant=zeniba-nethttp
cp -R "$here/unix-variant" "$work/mp/ports/unix/variants/$variant"

rustlib="$work/rules/libhttp.a"
build() {
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant \
    USER_C_MODULES="$here/usermod" \
    ZH_ROOT="$root" ZH_WORK="$work" ZH_RUNTIME_DIR="$work/runtime" \
    ZH_MPY="$work/mp" ZH_MBED="$mbed" ZH_LWIP="$lwip" ZH_OPTS="$opts" \
    ZH_TRUST_PURE="$trust" ZH_RUST_LIB="$rustlib" \
    ZH_LWIP_LIB="$work/liblwip.a" ZH_MBED_LIB="$work/libmbedtls.a" \
    >> "$work/build-log" 2>&1 || { cat "$work/build-log"; return 1; }
}
exe="$work/mp/ports/unix/build-$variant/micropython"
build
echo "ok   unix port built"

run_test() { # output log
  ASAN_OPTIONS=detect_leaks=0:exitcode=1 UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
    MICROPYPATH= timeout -k 5 600 "$exe" "$here/test_http_client.py" "$work/fixtures" > "$1" 2>&1
}
rc=0
run_test "$work/test-log" || rc=$?
cat "$work/test-log"
if [ "$rc" -ne 0 ]; then
  echo "FAIL test run (exit $rc)"
  exit 1
fi
grep -qx 'http client: ok' "$work/test-log"
echo "ok   test run (status 0)"

status=0
for m in $(seq 1 "${#mutants[@]}"); do
  entry=${mutants[m-1]}
  file=${entry%%|*}
  rest=${entry#*|}
  expect=${rest%%|*}
  edit=${rest#*|}
  cp "$runtime/znet_http_client.c" "$work/runtime/znet_http_client.c"
  if [ "$file" = "http.rs" ] || [ "$file" = "request.rs" ]; then
    rules "$work/mutant$m-rules" "$rs/ffi/http.rs"
    if [ "$file" = "http.rs" ]; then
      target="$work/mutant$m-rules/net/ffi/http.rs"
      orig="$rs/ffi/http.rs"
    else
      target="$work/mutant$m-rules/net/http/request.rs"
      orig="$rs/http/request.rs"
    fi
    sed -i "$edit" "$target"
    if cmp -s "$orig" "$target"; then
      echo "FAIL mutant $m did not apply"; status=1; continue
    fi
    rustc --edition 2024 --crate-type staticlib -C panic=abort -O \
      -o "$work/mutant$m-rules/libhttp.a" "$work/mutant$m-rules/http_bridge.rs"
    rustlib="$work/mutant$m-rules/libhttp.a"
  else
    sed -i "$edit" "$work/runtime/znet_http_client.c"
    if cmp -s "$runtime/znet_http_client.c" "$work/runtime/znet_http_client.c"; then
      echo "FAIL mutant $m did not apply"; status=1; continue
    fi
    rustlib="$work/rules/libhttp.a"
  fi
  if ! build; then echo "FAIL mutant $m does not build"; status=1; continue; fi
  rc=0
  run_test "$work/mutant$m.log" || rc=$?
  if [ "$rc" -eq 0 ]; then
    echo "FAIL mutant $m was not caught"; status=1
  elif grep -q "^FAIL $expect:" "$work/mutant$m.log"; then
    echo "ok   mutant $m caught by: $expect"
  else
    grep '^FAIL ' "$work/mutant$m.log" || tail -n 20 "$work/mutant$m.log"
    echo "FAIL mutant $m failed elsewhere (exit $rc)"; status=1
  fi
  if [ "$file" = "http.rs" ] || [ "$file" = "request.rs" ]; then
    rustlib="$work/rules/libhttp.a"
  fi
done
# Restore the clean C source and Rust library for any later use.
cp "$runtime/znet_http_client.c" "$work/runtime/znet_http_client.c"
rustlib="$work/rules/libhttp.a"
if [ "$status" -eq 0 ]; then
  echo "http client host tests: ok"
fi
exit "$status"
