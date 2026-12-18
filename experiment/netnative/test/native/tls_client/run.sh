#!/usr/bin/env bash
# N36: build and run the verified TLS client host tests.
#
# usage: run.sh <firmware/net> <pinned lwIP source tree> <lwipopts directory>
#               <pinned Mbed TLS source tree> <pinned MicroPython source tree>
#               <work directory>
#
# Needs openssl on PATH for the fixtures (gen.sh). Builds the pinned Mbed TLS
# with MicroPython's rp2 configuration unchanged, with ASan and UBSan and
# optimised without them, then test_tls_client.c with tls_client.c,
# tls_bio.c, the N30 to N33 stream files, the pure functions of trust.c and
# the unmodified lwIP core against each, and runs both. Then plants each
# mutant below into a copy of tls_client.c and requires the named case to
# fail it. Last, compiles tls_client.c for the Cortex-M33 if
# arm-none-eabi-gcc is on PATH. Writes only below the work directory.
set -euo pipefail

net=$1
lwip=$2
opts=$3
mbed=$4
mpy=$5
work=$6
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-cc}
jobs=${JOBS:-4}

# Each mutant: the case that must catch it, then a sed expression on tls_client.c.
mutants=(
  "leaf from another CA with the same issuer name|s/MBEDTLS_SSL_VERIFY_REQUIRED/MBEDTLS_SSL_VERIFY_NONE/"
  "wrong name|s/MBEDTLS_SSL_VERIFY_REQUIRED/MBEDTLS_SSL_VERIFY_OPTIONAL/"
  "wrong name|s/^    ret = mbedtls_ssl_set_hostname(\&c->ssl, p->host);/    ret = 0;/"
  "wrong name|s/    if (flags \& MBEDTLS_X509_BADCERT_CN_MISMATCH)/    if (0)/"
  "expired leaf|s/    if (flags \& (MBEDTLS_X509_BADCERT_EXPIRED | MBEDTLS_X509_BADCERT_FUTURE))/    if (flags \& MBEDTLS_X509_BADCERT_FUTURE)/"
  "unset clock: ERR_CLOCK when checked, cert-time otherwise|s/^    if (p->check_clock \&\& zt_clock_check(p->utc_year) != ZT_OK)/    if (0)/"
  "malformed, empty and stale anchors fail before any byte|s/^    if (zt_current(p->anchor) != ZT_OK)/    if (0)/"
  "malformed, empty and stale anchors fail before any byte|s/^    if (ret != 0)\$/    if (ret < 0)/"
  "valid chain, name and dates with SNI|s/^    mbedtls_ssl_conf_ca_chain(\&c->conf, \&c->ca, NULL);/    (void)0;/"
  "valid chain, name and dates with SNI|/^zn_status_t zn_tls_client_write/,/^}/s/c->state != ZN_TLS_CLIENT_READY/c->state == ZN_TLS_CLIENT_NONE/"
  "wrong name|/^zn_status_t zn_tls_client_write/,/^}/s/c->state != ZN_TLS_CLIENT_READY/c->state == ZN_TLS_CLIENT_NONE/"
  "wrong name|/^zn_status_t zn_tls_client_read/,/^}/s/c->state != ZN_TLS_CLIENT_READY/c->state == ZN_TLS_CLIENT_NONE/"
  "wrong name|/^zn_status_t zn_tls_client_close_notify/,/^}/s/c->state != ZN_TLS_CLIENT_READY/c->state == ZN_TLS_CLIENT_NONE/"
  "wrong name|s/^    if (c->state == ZN_TLS_CLIENT_FAILED)/    if (0)/"
  "no unverified fallback: a server without certificates|s/^        c->state = ZN_TLS_CLIENT_READY;/        c->state = ZN_TLS_CLIENT_READY; return ZN_STATUS_OK;/;s/^    if (c->bio.tls_err == MBEDTLS_ERR_X509_CERT_VERIFY_FAILED) {/    if (st != ZN_STATUS_OK) { c->state = ZN_TLS_CLIENT_READY; return ZN_STATUS_OK; }\n    if (c->bio.tls_err == MBEDTLS_ERR_X509_CERT_VERIFY_FAILED) {/"
  "leaf from another CA with the same issuer name|s/^        return fail(c, st, cert_code(c->verify_flags), c->bio.tls_err);/        return fail(c, st, ZN_TLS_ERR_TLS, c->bio.tls_err);/"
  "malformed, empty and stale anchors fail before any byte|s/^    if (c->ca.version == 0 || c->ca.raw.len == 0)/    if (0)/;s/^    int ret = mbedtls_x509_crt_parse(\&c->ca, p->anchor->der, zt_parse_len(p->anchor));/    int ret = mbedtls_x509_crt_parse(\&c->ca, p->anchor->der, zt_parse_len(p->anchor)); ret = 0;/"
  "arguments|s/ || p->host\[0\] == '\\\\0'//"
)

mkdir -p "$work"
PATH=$PATH bash "$here/gen.sh" "$work/fixtures"

mbed_flags=(-std=gnu11 -DMBEDTLS_CONFIG_FILE='"mbedtls_config_port.h"'
            -I "$here/shim" -I "$mpy" -I "$mpy/ports/rp2/mbedtls"
            -I "$mbed/include" -I "$mbed/library")

# The pinned configuration must be the one the image uses.
cfg="$mpy/extmod/mbedtls/mbedtls_config_common.h"
grep -q '^#define MBEDTLS_X509_CRT_PARSE_C' "$cfg"
grep -q '^#define MBEDTLS_HAVE_TIME_DATE' "$cfg"
grep -q '^#define MBEDTLS_SSL_SERVER_NAME_INDICATION' "$cfg"
grep -q '^#define MBEDTLS_KEY_EXCHANGE_ECDHE_ECDSA_ENABLED' "$cfg"
grep -q '^#define MBEDTLS_PLATFORM_TIME_MACRO rp2_rtctime_seconds' "$mpy/ports/rp2/mbedtls/mbedtls_config_port.h"

build_mbed() { # name, flags...
  local name=$1; shift
  local dir="$work/mbedtls-$name"
  mkdir -p "$dir"
  find "$mbed/library" -maxdepth 1 -name '*.c' | sort > "$dir/sources"
  test "$(wc -l < "$dir/sources")" -gt 80
  local n=0 s
  while read -r s; do
    "$cc" "${mbed_flags[@]}" -w "$@" -c "$s" -o "$dir/$(basename "$s" .c).o" &
    n=$((n + 1))
    if [ $((n % jobs)) -eq 0 ]; then wait; fi
  done < "$dir/sources"
  wait
  while read -r s; do
    test -s "$dir/$(basename "$s" .c).o" ||
      "$cc" "${mbed_flags[@]}" -w "$@" -c "$s" -o "$dir/$(basename "$s" .c).o"
  done < "$dir/sources"
  ar rcs "$work/libmbedtls-$name.a" "$dir"/*.o
}

# The pure functions of trust.c (N34): from zt_current to before zt_clear,
# and from zt_clock_check to the end, with the file's includes that need no
# MicroPython.
trust="$work/trust_pure.c"
{
  echo '#include <string.h>'
  echo '#include "trust.h"'
  echo 'uint32_t zpv_generation(void);'
  echo 'int zpv_attached(void);'
  sed -n '/^zt_result_t zt_current(/,/^void zt_clear(/p' "$net/trust.c" | sed '$d'
  sed -n '/^zt_result_t zt_clock_check(/,$p' "$net/trust.c"
} > "$trust"
grep -q '^zt_result_t zt_der_shape(' "$trust"
grep -q '^size_t zt_parse_len(' "$trust"

lwip_srcs=()
mapfile -t lwip_srcs < <(find "$lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                         find "$lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort)
test "${#lwip_srcs[@]}" -gt 15

wraps=mem_malloc,--wrap=mem_free,--wrap=memp_malloc,--wrap=memp_free
wraps+=,--wrap=zn_tcp_rx_read,--wrap=zn_tcp_tx_write,--wrap=zn_tcp_rx_pcb,--wrap=zn_tcp_rx_info
wraps+=,--wrap=mbedtls_cipher_auth_encrypt_ext,--wrap=mbedtls_cipher_auth_decrypt_ext
wraps+=,--wrap=mbedtls_ssl_write

common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation
        -DMBEDTLS_CONFIG_FILE='"mbedtls_config_port.h"'
        -I "$here/shim" -I "$mpy" -I "$mpy/ports/rp2/mbedtls" -I "$mbed/include" -I "$mbed/library"
        -I "$opts" -I "$net" -I "$lwip/src/include")

build() { # name, tls_client.c, mbedtls library, extra flags...
  local name=$1 client=$2 lib=$3; shift 3
  local dir="$work/$name-obj"
  mkdir -p "$dir"
  "$cc" "${common[@]}" "$@" -c "$client" -o "$dir/tls_client.o"
  "$cc" "${common[@]}" "$@" -c "$here/test_tls_client.c" -o "$dir/test.o"
  "$cc" "${common[@]}" "$@" -c "$trust" -o "$dir/trust_pure.o"
  for f in tls_bio tcp_close tcp_rx tcp_connect tcp_tx queue; do
    "$cc" "${common[@]}" "$@" -c "$net/$f.c" -o "$dir/$f.o"
  done
  "$cc" "${common[@]}" "$@" -o "$work/$name" "$dir"/*.o "${lwip_srcs[@]}" "$lib" \
    -Wl,--wrap=$wraps
}

status=0
RUN_TIMEOUT_S=${RUN_TIMEOUT_S:-600}
run() { # name, environment...
  local name=$1 rc=0; shift
  env "$@" timeout -k 5 "$RUN_TIMEOUT_S" "$work/$name" "$work/fixtures" > "$work/$name.log" 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    if [ "$name" = sanitized ]; then grep -v '^case \|^note ' "$work/$name.log"; fi
    grep '^note ' "$work/$name.log" | sed "s/^note /note $name /" || true
    echo "ok   build $name (status 0)"
  else
    cat "$work/$name.log"
    echo "FAIL build $name (exit $rc)"; status=1
  fi
}

san=(-O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all)
build_mbed sanitized "${san[@]}"
build_mbed plain -O2

build sanitized "$net/tls_client.c" "$work/libmbedtls-sanitized.a" "${san[@]}"
run sanitized ASAN_OPTIONS=detect_leaks=1
build plain "$net/tls_client.c" "$work/libmbedtls-plain.a" -O2
run plain

for m in $(seq 1 "${#mutants[@]}"); do
  entry=${mutants[m-1]}
  expect=${entry%%|*}
  edit=${entry#*|}
  dir="$work/mutant$m-src"
  mkdir -p "$dir"
  sed "$edit" "$net/tls_client.c" > "$dir/tls_client.c"
  if cmp -s "$net/tls_client.c" "$dir/tls_client.c"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m" "$dir/tls_client.c" "$work/libmbedtls-plain.a" -O1 -Wno-unused-variable \
    -Wno-unused-function -Wno-unused-but-set-variable
  rc=0
  timeout -k 5 "$RUN_TIMEOUT_S" "$work/mutant$m" "$work/fixtures" \
    > "$work/mutant$m.log" 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    cat "$work/mutant$m.log"
    echo "FAIL mutant $m was not caught"; status=1
  elif grep -q "^FAIL $expect" "$work/mutant$m.log"; then
    echo "ok   mutant $m caught by: $expect"
  else
    grep '^FAIL ' "$work/mutant$m.log" || tail -n 20 "$work/mutant$m.log"
    echo "FAIL mutant $m failed elsewhere (exit $rc)"; status=1
  fi
done

if command -v arm-none-eabi-gcc > /dev/null; then
  if arm-none-eabi-gcc -std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter -Wno-address \
       -mcpu=cortex-m33 -mthumb -mfloat-abi=soft -Os \
       -DMBEDTLS_CONFIG_FILE='"mbedtls_config_port.h"' \
       -I "$here/shim" -I "$mpy" -I "$mpy/ports/rp2/mbedtls" -I "$mbed/include" \
       -I "$opts" -I "$net" -I "$lwip/src/include" \
       -c "$net/tls_client.c" -o "$work/tls_client.arm.o"; then
    echo "ok   arm compile ($(arm-none-eabi-size -B "$work/tls_client.arm.o" | awk 'NR==2 {print "tls_client text " $1 " data " $2 " bss " $3}'))"
  else
    echo "FAIL arm compile tls_client"; status=1
  fi
fi

if [ "$status" -eq 0 ]; then
  echo "tls client host tests: ok"
fi
exit "$status"
