#!/usr/bin/env bash
# N35: build and run the TLS transport host tests.
#
# usage: run.sh <firmware/net> <pinned lwIP source tree> <lwipopts directory>
#               <pinned Mbed TLS source tree> <pinned MicroPython source tree>
#               <work directory>
#
# Builds the pinned Mbed TLS library with MicroPython's rp2 configuration
# (ports/rp2/mbedtls/mbedtls_config_port.h, unchanged; shim/py/mpconfig.h
# stands in for the MicroPython headers) twice, with AddressSanitizer and
# UndefinedBehaviorSanitizer and optimised without them. Then builds
# test_tls_bio.c with firmware/net/tls_bio.c, tcp_close.c, tcp_rx.c,
# tcp_connect.c, tcp_tx.c and the unmodified lwIP core against each and
# runs both. Then plants each mutant below into a copy of tls_bio.c and
# requires the named case to fail it. Last, compiles tls_bio.c for the
# Cortex-M33 against the same configuration if arm-none-eabi-gcc is on PATH.
# Writes only below the work directory.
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

# Each mutant: the case that must catch it, then a sed expression on tls_bio.c.
mutants=(
  "handshake and echo with the lock released around crypto|/^int zn_tls_bio_recv/,/^}/s/^    bio->lock.lock(bio->lock.ctx);/    (void)0;/"
  "handshake and echo with the lock released around crypto|/^int zn_tls_bio_send/,/^}/s/^    bio->lock.unlock(bio->lock.ctx);/    (void)0;/"
  "arguments and callbacks outside a call|/^int zn_tls_bio_send/,/^}/s/if (bio == NULL || !bio->in_call || bio->locked) {/if (bio == NULL) {/"
  "WANT direction changes during the handshake|s/bio->want = ZN_TLS_BIO_WANT_WRITE;/bio->want = ZN_TLS_BIO_WANT_READ;/"
  "same-argument write retry and no duplicate bytes|s/if (bio->pending \&\& (buf != bio->pending_buf || len != bio->pending_len)) {/if (0) {/"
  "same-argument write retry and no duplicate bytes|s/if (bio->pending \&\& (buf != bio->pending_buf || len != bio->pending_len)) {/if (bio->pending \&\& len != bio->pending_len) {/"
  "WANT direction changes during the handshake|/^zn_status_t zn_tls_bio_write/,/^}/s/^        bio->pending = 0;/        (void)0;/"
  "Mbed TLS allocation failures at every client allocation|s/^            return 1;/            return 0;/"
  "Mbed TLS allocation failures at every client allocation|/^static zn_status_t enter/,/^}/s/^        return bio->failed;/        (void)0;/"
  "transport failures, EOF and close_notify|s/^        st = ZN_STATUS_CLOSED;/        st = ZN_STATUS_IO;/"
  "transport failures, EOF and close_notify|s/^        return ZN_STATUS_OK; \/\/ EOF, as modtls/        return map_error(bio, ret);/"
  "transport failures, EOF and close_notify|/^static int transport_failed/,/^}/s/^        bio->transport = st;/        (void)st;/"
  "partial records in both directions|s/^    return (int)written;/    return (int)len;/"
  "transport failures, EOF and close_notify|/^int zn_tls_bio_send/,/^}/s/^        st = zn_tcp_rx_info(bio->rx, \&bio->identity, \&info);/        st = ZN_STATUS_OK; info.status = ZN_STATUS_IO;/"
  "transport failures, EOF and close_notify|s/^        bio->eof = ZN_TLS_BIO_EOF_TRANSPORT;/        (void)0;/"
  "same-argument write retry and no duplicate bytes|/^static zn_status_t enter/,/^}/s/if (bio->hold != ZN_TLS_BIO_OP_NONE \&\& bio->hold != op) {/if (0) {/"
  "WANT direction changes during the handshake|s/        bio->hold = (op == ZN_TLS_BIO_OP_WRITE || bio->want == ZN_TLS_BIO_WANT_WRITE)/        bio->hold = (op == ZN_TLS_BIO_OP_WRITE)/"
  "close_notify is sent once and never consumed by a write|s/^    if (bio->closing == 2)/    if (0)/"
  "close_notify is sent once and never consumed by a write|s/^    if (bio->hold == ZN_TLS_BIO_OP_NONE \&\& !mbedtls_ssl_is_handshake_over(bio->ssl))/    if (0)/"
  "close_notify is sent once and never consumed by a write|/^zn_status_t zn_tls_bio_write/,/^}/s/^    if (bio->closing)/    if (0)/"
  "close_notify is sent once and never consumed by a write|/^zn_status_t zn_tls_bio_write/,/^}/s/^        bio->hold = ZN_TLS_BIO_OP_NONE;/        (void)0;/"
  "a HelloRequest read while a write waits sends nothing|s/^    bio->quiet = other;/    bio->quiet = 0;/"
  "a HelloRequest read while a write waits sends nothing|/^zn_status_t zn_tls_bio_read/,/^}/s/^        bio->want = bio->hold_want;/        (void)0;/"
  "same-argument write retry and no duplicate bytes|/^static zn_status_t enter/,/^}/s/^        bio->want = bio->hold_want;/        (void)0;/"
  "same-argument write retry and no duplicate bytes|/^zn_status_t zn_tls_bio_write/,/^}/s/^        bio->want = bio->hold_want;/        (void)0;/"
  "same-argument write retry and no duplicate bytes|s/^        bio->hold_want = bio->hold != ZN_TLS_BIO_OP_NONE ? bio->want : ZN_TLS_BIO_WANT_NONE;/        (void)0;/"
  "a read beside a holder leaves the handshake to the holder|s/^    if (other \&\& !mbedtls_ssl_is_handshake_over(bio->ssl)) {/    if (0) {/"
)

mkdir -p "$work"

mbed_flags=(-std=gnu11 -DMBEDTLS_CONFIG_FILE='"mbedtls_config_port.h"'
            -I "$here/shim" -I "$mpy" -I "$mpy/ports/rp2/mbedtls"
            -I "$mbed/include" -I "$mbed/library")

# The pinned configuration must be the one the image uses.
grep -q '^#define MBEDTLS_SSL_OUT_CONTENT_LEN (4096)' "$mpy/extmod/mbedtls/mbedtls_config_common.h"
grep -q '^#define MBEDTLS_KEY_EXCHANGE_PSK_ENABLED' "$mpy/extmod/mbedtls/mbedtls_config_common.h"
grep -q '^#define MBEDTLS_PLATFORM_STD_CALLOC m_tracked_calloc' "$mpy/extmod/mbedtls/mbedtls_config_common.h"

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
  # A failed compile leaves no object; stop with its error.
  while read -r s; do
    test -s "$dir/$(basename "$s" .c).o" ||
      "$cc" "${mbed_flags[@]}" -w "$@" -c "$s" -o "$dir/$(basename "$s" .c).o"
  done < "$dir/sources"
  ar rcs "$work/libmbedtls-$name.a" "$dir"/*.o
}

lwip_srcs=()
mapfile -t lwip_srcs < <(find "$lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                         find "$lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort)
test "${#lwip_srcs[@]}" -gt 15

wraps=mem_malloc,--wrap=mem_free,--wrap=memp_malloc,--wrap=memp_free
wraps+=,--wrap=zn_tcp_rx_read,--wrap=zn_tcp_tx_write,--wrap=zn_tcp_rx_pcb,--wrap=zn_tcp_rx_info
wraps+=,--wrap=mbedtls_cipher_auth_encrypt_ext,--wrap=mbedtls_cipher_auth_decrypt_ext
wraps+=,--wrap=mbedtls_ssl_handshake,--wrap=mbedtls_ssl_close_notify
wraps+=,--wrap=mbedtls_ssl_write,--wrap=mbedtls_ssl_read

common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation
        -DMBEDTLS_CONFIG_FILE='"mbedtls_config_port.h"'
        -I "$here/shim" -I "$mpy" -I "$mpy/ports/rp2/mbedtls" -I "$mbed/include" -I "$mbed/library"
        -I "$opts" -I "$net" -I "$lwip/src/include")

build() { # name, tls_bio.c, mbedtls library, extra flags...
  local name=$1 bio=$2 lib=$3; shift 3
  local dir="$work/$name-obj"
  mkdir -p "$dir"
  # tls_bio.c and the stream files are separate objects so --wrap applies
  # to their calls into each other.
  "$cc" "${common[@]}" "$@" -c "$bio" -o "$dir/tls_bio.o"
  "$cc" "${common[@]}" "$@" -c "$here/test_tls_bio.c" -o "$dir/test.o"
  for f in tcp_close tcp_rx tcp_connect tcp_tx queue; do
    "$cc" "${common[@]}" "$@" -c "$net/$f.c" -o "$dir/$f.o"
  done
  "$cc" "${common[@]}" "$@" -o "$work/$name" "$dir"/*.o "${lwip_srcs[@]}" "$lib" \
    -Wl,--wrap=$wraps
}

status=0
RUN_TIMEOUT_S=${RUN_TIMEOUT_S:-600}
run() { # name, environment...
  local name=$1 rc=0; shift
  env "$@" timeout -k 5 "$RUN_TIMEOUT_S" "$work/$name" > "$work/$name.log" 2>&1 || rc=$?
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

build sanitized "$net/tls_bio.c" "$work/libmbedtls-sanitized.a" "${san[@]}"
run sanitized ASAN_OPTIONS=detect_leaks=1
build plain "$net/tls_bio.c" "$work/libmbedtls-plain.a" -O2
run plain

for m in $(seq 1 "${#mutants[@]}"); do
  entry=${mutants[m-1]}
  expect=${entry%%|*}
  edit=${entry#*|}
  dir="$work/mutant$m-src"
  mkdir -p "$dir"
  sed "$edit" "$net/tls_bio.c" > "$dir/tls_bio.c"
  if cmp -s "$net/tls_bio.c" "$dir/tls_bio.c"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  build "mutant$m" "$dir/tls_bio.c" "$work/libmbedtls-sanitized.a" -Wno-unused-variable \
    -Wno-unused-function -Wno-unused-but-set-variable "${san[@]}"
  rc=0
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 "$RUN_TIMEOUT_S" "$work/mutant$m" \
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
       -c "$net/tls_bio.c" -o "$work/tls_bio.arm.o"; then
    echo "ok   arm compile ($(arm-none-eabi-size -B "$work/tls_bio.arm.o" | awk 'NR==2 {print "tls_bio text " $1 " data " $2 " bss " $3}'))"
  else
    echo "FAIL arm compile tls_bio"; status=1
  fi
fi

if [ "$status" -eq 0 ]; then
  echo "tls bio host tests: ok"
fi
exit "$status"
