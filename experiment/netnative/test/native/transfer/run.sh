#!/usr/bin/env bash
# N40: build and run the transfer integration tests.
#
# usage: run.sh <repository root> <pinned lwIP source tree> <lwipopts directory>
#               <pinned Mbed TLS source tree> <pinned MicroPython source tree>
#               <work directory>
#
# Needs rustc and openssl on PATH. Copies firmware/src/net/transfer.rs and
# the leaves it uses unchanged next to transfer_bridge.rs and builds them as
# one static library. Builds the pinned Mbed TLS with MicroPython's rp2
# configuration unchanged, then test_transfer.c, which includes the N36
# harness, with tls_client.c, tls_bio.c, the N30 to N33 stream files, the
# pure functions of trust.c and the unmodified lwIP core, sanitized and
# plain, and runs both. Then plants each mutant below into a copy of
# transfer.rs and requires the named case to fail it. Writes only below the
# work directory.
set -euo pipefail

root=$1
lwip=$2
opts=$3
mbed=$4
mpy=$5
work=$6
here=$(cd "$(dirname "$0")" && pwd)
n36=$here/../tls_client
net=$root/firmware/net
rs=$root/firmware/src/net
cc=${CC:-cc}
jobs=${JOBS:-4}

# Each mutant: the case that must catch it, then a sed expression on transfer.rs.
mutants=(
  "one verified paced transfer|s/^            Phase::Handshake if !self.handshaken => {/            Phase::Handshake if false => {/"
  "full ring stops the reads and the peer|s/READ_STEP.min(self.ring.free()).min(head_left)/READ_STEP.min(head_left)/;s/^            Phase::Head | Phase::Body if self.read_size() > 0 => {/            Phase::Head | Phase::Body => {/"
  "full ring stops the reads and the peer|s/let consumer = self.ring.is_full() || self.phase == Phase::Drain;/let consumer = false;/"
  "drain closes the stream and waits for the owner|s/self.phase == Phase::Drain \&\& self.body.is_drained(\&self.ring)/self.phase == Phase::Drain/"
  "unset clock: clock when checked, cert-time otherwise|s/^            if self.check_clock {/            if false {/"
  "one verified paced transfer|s/^            self.stream = false;$/            self.stream = true;/"
)

mkdir -p "$work"
PATH=$PATH bash "$n36/gen.sh" "$work/fixtures"

rules() { # output dir, transfer.rs
  rm -rf "$1"
  mkdir -p "$1/net/http"
  cp "$here/transfer_bridge.rs" "$1/"
  cp "$rs/abi.rs" "$rs/schedule.rs" "$1/net/"
  cp "$2" "$1/net/transfer.rs"
  cp "$rs/http/body.rs" "$rs/http/head.rs" "$rs/http/legacy.rs" "$1/net/http/"
  chmod -R u+w "$1"
  rustc --edition 2024 --crate-type staticlib -C panic=abort -O \
    -o "$1/libtransfer.a" "$1/transfer_bridge.rs"
}
rules "$work/rules" "$rs/transfer.rs"
echo "ok   bridge library from transfer.rs"

mbed_flags=(-std=gnu11 -DMBEDTLS_CONFIG_FILE='"mbedtls_config_port.h"'
            -I "$n36/shim" -I "$mpy" -I "$mpy/ports/rp2/mbedtls"
            -I "$mbed/include" -I "$mbed/library")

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

# The pure functions of trust.c (N34), cut as the N36 run.sh does.
trust="$work/trust_pure.c"
{
  echo '#include <string.h>'
  echo '#include "trust.h"'
  echo 'uint32_t zpv_generation(void);'
  echo 'int zpv_attached(void);'
  sed -n '/^zt_result_t zt_current(/,/^void zt_clear(/p' "$net/trust.c" | sed '$d'
  sed -n '/^zt_result_t zt_clock_check(/,$p' "$net/trust.c"
} > "$trust"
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
        -Wno-address -Wno-format-truncation -Wno-unused-function
        -DMBEDTLS_CONFIG_FILE='"mbedtls_config_port.h"'
        -I "$n36" -I "$n36/shim" -I "$mpy" -I "$mpy/ports/rp2/mbedtls" -I "$mbed/include"
        -I "$mbed/library" -I "$opts" -I "$net" -I "$lwip/src/include")

build() { # name, bridge library, mbedtls library, extra flags...
  local name=$1 rules=$2 lib=$3; shift 3
  local dir="$work/$name-obj"
  mkdir -p "$dir"
  "$cc" "${common[@]}" "$@" -c "$here/test_transfer.c" -o "$dir/test.o"
  "$cc" "${common[@]}" "$@" -c "$trust" -o "$dir/trust_pure.o"
  for f in tls_client tls_bio tcp_close tcp_rx tcp_connect tcp_tx queue; do
    "$cc" "${common[@]}" "$@" -c "$net/$f.c" -o "$dir/$f.o"
  done
  "$cc" "${common[@]}" "$@" -o "$work/$name" "$dir"/*.o "${lwip_srcs[@]}" "$rules" "$lib" \
    -Wl,--wrap=$wraps -lpthread -ldl -lm
}

status=0
RUN_TIMEOUT_S=${RUN_TIMEOUT_S:-900}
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

build sanitized "$work/rules/libtransfer.a" "$work/libmbedtls-sanitized.a" "${san[@]}"
# The bridge leaks each ring on purpose (a transfer borrows it for the
# process lifetime), so leak detection stays off here; N36 runs it on.
run sanitized ASAN_OPTIONS=detect_leaks=0
build plain "$work/rules/libtransfer.a" "$work/libmbedtls-plain.a" -O2
run plain

for m in $(seq 1 "${#mutants[@]}"); do
  entry=${mutants[m-1]}
  expect=${entry%%|*}
  edit=${entry#*|}
  dir="$work/mutant$m-src"
  mkdir -p "$dir"
  sed "$edit" "$rs/transfer.rs" > "$dir/transfer.rs"
  if cmp -s "$rs/transfer.rs" "$dir/transfer.rs"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  rules "$dir/rules" "$dir/transfer.rs" 2> "$dir/rustc.log"
  build "mutant$m" "$dir/rules/libtransfer.a" "$work/libmbedtls-plain.a" -O1
  rc=0
  timeout -k 5 "$RUN_TIMEOUT_S" "$work/mutant$m" "$work/fixtures" \
    > "$work/mutant$m.log" 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    echo "FAIL mutant $m was not caught"; status=1
  elif grep -q "^FAIL $expect" "$work/mutant$m.log"; then
    echo "ok   mutant $m caught by: $expect"
  else
    grep '^FAIL ' "$work/mutant$m.log" || tail -n 20 "$work/mutant$m.log"
    echo "FAIL mutant $m failed elsewhere (exit $rc)"; status=1
  fi
done

if [ "$status" -eq 0 ]; then
  echo "transfer integration tests: ok"
fi
exit "$status"
