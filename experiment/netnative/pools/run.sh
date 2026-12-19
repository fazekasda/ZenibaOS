#!/usr/bin/env bash
# N55: build and run the lwIP pool experiments.
#
# usage: run.sh <repository root> <pinned lwIP source tree> <N07 lwipopts directory>
#               <pinned Mbed TLS source tree> <pinned MicroPython source tree>
#               <work directory>
#
# Needs rustc and openssl on PATH. Builds the pieces of the N40 transfer test
# the same way its run.sh does (the unchanged transfer.rs as a static
# library, the pinned Mbed TLS with MicroPython's rp2 configuration, the N36
# fixtures, the N30 to N33 stream files and the N54 listener), plus
# test_pools.c, which includes test_transfer.c with only its main renamed.
#
# The lwIP core is the pinned one with one change: a copy of tcp.c gets
# counters in the three places tcp_alloc can kill a connection
# (tcp_kill_prio, tcp_kill_state, tcp_kill_timewait). The counters read
# nothing and change no behaviour; the greps below prove each landed.
#
# Each configuration (include/<name>/lwipopts.h) is built sanitized and
# plain and run. Then each planted mutant (a changed pool figure, a changed
# tcp_kill_prio, a blind eviction counter) is built into the proposed
# configuration and must fail the named case. Writes only below the work
# directory.
set -euo pipefail

root=$1
lwip=$2
opts=$3
mbed=$4
mpy=$5
work=$6
here=$(cd "$(dirname "$0")" && pwd)
n36=$root/experiment/netnative/test/native/tls_client
n40=$root/experiment/netnative/test/native/transfer
net=$root/firmware/net
rs=$root/firmware/src/net
cc=${CC:-cc}
jobs=${JOBS:-4}

# label:include directory:extra flags
configs=(
  "stock:stock:"
  "proposed:proposed:"
  "heap16:proposed:-DPOOLS_DEV_MEM_SIZE=16000"
)
# POOLS_CONFIGS replaces the list (one label:directory:flags per line).
[ -z "${POOLS_CONFIGS:-}" ] || mapfile -t configs <<< "$POOLS_CONFIGS"

# Each mutant: the case that must catch it, then the flags that plant it in the
# proposed configuration. -D flags change a pool figure. SED:<expression> edits
# the counted copy of tcp.c. BLIND hides the eviction counters from the cases.
mutants=(
  "full model|-DPOOLS_DEV_TCP_PCB=8"
  "full model|-DPOOLS_DEV_TCP_LISTEN=1"
  "full model|-DPOOLS_DEV_TCP_SEG=33"
  "full model|-DPOOLS_DEV_PBUF_POOL=32 -DPOOLS_DEV_TCP_SEG=48"
  "no active eviction when the pool is full|SED:s/^  mprio--;\$/  (void)mprio;/"
  "control: a lower priority stream is killed and counted|-DPOOLS_BLIND=1"
  "ACK allocation under a full heap|-DPOOLS_DEV_MEM_SIZE=3000"
  "four stalled readers|-DPOOLS_DEV_PBUF_POOL=9"
)

mkdir -p "$work"
PATH=$PATH bash "$n36/gen.sh" "$work/fixtures"

rules() { # output dir
  rm -rf "$1"
  mkdir -p "$1/net/http"
  cp "$n40/transfer_bridge.rs" "$1/"
  cp "$rs/abi.rs" "$rs/schedule.rs" "$rs/transfer.rs" "$1/net/"
  cp "$rs/http/body.rs" "$rs/http/head.rs" "$rs/http/legacy.rs" "$1/net/http/"
  chmod -R u+w "$1"
  rustc --edition 2024 --crate-type staticlib -C panic=abort -O \
    -o "$1/libtransfer.a" "$1/transfer_bridge.rs"
}
rules "$work/rules"
echo "ok   bridge library from transfer.rs"

# The N40 cases with only their main renamed.
sed 's/^int main(int argc, char \*\*argv) {$/int transfer_main(int argc, char **argv) {/' \
  "$n40/test_transfer.c" > "$work/transfer_cases.c"
grep -q '^int transfer_main(int argc, char \*\*argv) {$' "$work/transfer_cases.c"
test "$(grep -c '^int main(' "$work/transfer_cases.c")" -eq 0
echo "ok   N40 cases included with main renamed"

# The counted copy of tcp.c.
counted() { # output file, extra sed expression or empty
  local out=$1 extra=${2:-}
  sed -e '0,/^#include "lwip\/opt.h"/s//&\nunsigned zp_kill_prio, zp_kill_timewait, zp_kill_state[2];/' \
      -e 's|LWIP_DEBUGF(TCP_DEBUG, ("tcp_kill_prio: killing|zp_kill_prio++; &|' \
      -e 's|LWIP_DEBUGF(TCP_DEBUG, ("tcp_kill_timewait: killing|zp_kill_timewait++; &|' \
      -e "s|/\\* Don't send a RST, since no data is lost. \\*/|zp_kill_state[state == LAST_ACK]++;|" \
      ${extra:+-e "$extra"} "$lwip/src/core/tcp.c" > "$out"
}
counted "$work/tcp_counted.c"
test "$(grep -c '^unsigned zp_kill_prio' "$work/tcp_counted.c")" -eq 1
test "$(grep -c 'zp_kill_prio++' "$work/tcp_counted.c")" -eq 1
test "$(grep -c 'zp_kill_timewait++' "$work/tcp_counted.c")" -eq 1
test "$(grep -c 'zp_kill_state\[state == LAST_ACK\]++' "$work/tcp_counted.c")" -eq 1
# Nothing else changed: dropping the four additions gives the pinned file.
diff <(grep -v 'zp_kill_prio, zp_kill_timewait' "$work/tcp_counted.c" |
       sed -e 's|zp_kill_prio++; ||' -e 's|zp_kill_timewait++; ||' \
           -e 's|zp_kill_state\[state == LAST_ACK\]++;|/* Don'"'"'t send a RST, since no data is lost. */|') \
     "$lwip/src/core/tcp.c" > /dev/null
echo "ok   counters added to a copy of tcp.c, nothing else changed"

mbed_flags=(-std=gnu11 -DMBEDTLS_CONFIG_FILE='"mbedtls_config_port.h"'
            -I "$n36/shim" -I "$mpy" -I "$mpy/ports/rp2/mbedtls"
            -I "$mbed/include" -I "$mbed/library")

build_mbed() { # name, flags...
  local name=$1; shift
  local dir="$work/mbedtls-$name"
  test -s "$work/libmbedtls-$name.a" && return 0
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
mapfile -t lwip_srcs < <(find "$lwip/src/core" -maxdepth 1 -name '*.c' ! -name tcp.c | sort;
                         find "$lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort)
test "${#lwip_srcs[@]}" -gt 15

wraps=mem_malloc,--wrap=mem_free,--wrap=memp_malloc,--wrap=memp_free
wraps+=,--wrap=zn_tcp_rx_read,--wrap=zn_tcp_tx_write,--wrap=zn_tcp_rx_pcb,--wrap=zn_tcp_rx_info
wraps+=,--wrap=mbedtls_cipher_auth_encrypt_ext,--wrap=mbedtls_cipher_auth_decrypt_ext
wraps+=,--wrap=mbedtls_ssl_write

common=(-std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter
        -Wno-address -Wno-format-truncation -Wno-unused-function
        -DMBEDTLS_CONFIG_FILE='"mbedtls_config_port.h"'
        -I "$work" -I "$here" -I "$n36" -I "$n36/shim" -I "$mpy" -I "$mpy/ports/rp2/mbedtls"
        -I "$mbed/include" -I "$mbed/library" -I "$net" -I "$lwip/src/include")

build() { # name, label, include directory, tcp.c to use, mbedtls library, extra flags...
  local name=$1 label=$2 cfg=$3 tcpc=$4 lib=$5; shift 5
  local dir="$work/$name-obj"
  local inc=(-I "$here/include/$cfg" -I "$here/include" -I "$opts")
  mkdir -p "$dir"
  "$cc" "${common[@]}" "${inc[@]}" -DPOOLS_NAME="\"$label\"" "$@" -c "$here/test_pools.c" -o "$dir/test.o"
  "$cc" "${common[@]}" "${inc[@]}" "$@" -c "$trust" -o "$dir/trust_pure.o"
  for f in tls_client tls_bio tcp_close tcp_rx tcp_connect tcp_tx tcp_listen queue; do
    "$cc" "${common[@]}" "${inc[@]}" "$@" -c "$net/$f.c" -o "$dir/$f.o"
  done
  "$cc" "${common[@]}" "${inc[@]}" "$@" -o "$work/$name" "$dir"/*.o "${lwip_srcs[@]}" "$tcpc" \
    "$work/rules/libtransfer.a" "$lib" -Wl,--wrap=$wraps -lpthread -ldl -lm
}

status=0
# POOLS_ONLY: run only the configurations and cases named (comma lists) and no mutants.
only_cfg=${POOLS_ONLY:-}
only_case=${POOLS_CASES:-}
RUN_TIMEOUT_S=${RUN_TIMEOUT_S:-1800}
run() { # name, label, environment...
  local name=$1 label=$2 rc=0; shift 2
  env "$@" timeout -k 5 "$RUN_TIMEOUT_S" "$work/$name" "$work/fixtures" ${only_case:+"$only_case"} > "$work/$name.log" 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    if [ "$label" = sanitized ]; then grep -v '^case \|^note ' "$work/$name.log"; fi
    grep '^note ' "$work/$name.log" | sed "s/^note /note $label /" || true
    echo "ok   build $name (status 0)"
  else
    cat "$work/$name.log"
    echo "FAIL build $name (exit $rc)"; status=1
  fi
}

san=(-O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all)
build_mbed sanitized "${san[@]}"
build_mbed plain -O2

for entry in "${configs[@]}"; do
  IFS=: read -r cfg dir extra <<< "$entry"
  [ -z "$only_cfg" ] || case ",$only_cfg," in *",$cfg,"*) ;; *) continue ;; esac
  flags=()
  [ -z "$extra" ] || read -ra flags <<< "$extra"
  build "$cfg-sanitized" "$cfg" "$dir" "$work/tcp_counted.c" "$work/libmbedtls-sanitized.a" "${san[@]}" "${flags[@]}"
  # The bridge leaks each ring on purpose (a transfer borrows it for the
  # process lifetime), so leak detection stays off here as in N40.
  run "$cfg-sanitized" sanitized ASAN_OPTIONS=detect_leaks=0
  build "$cfg-plain" "$cfg" "$dir" "$work/tcp_counted.c" "$work/libmbedtls-plain.a" -O2 "${flags[@]}"
  run "$cfg-plain" plain
done

[ -z "$only_cfg" ] || mutants=()
for m in $(seq 1 "${#mutants[@]}"); do
  entry=${mutants[m-1]}
  expect=${entry%%|*}
  how=${entry#*|}
  tcpc="$work/tcp_counted.c"
  flags=()
  case "$how" in
    SED:*)
      tcpc="$work/mutant$m-tcp.c"
      counted "$tcpc" "${how#SED:}"
      if cmp -s "$tcpc" "$work/tcp_counted.c"; then
        echo "FAIL mutant $m did not apply"; status=1; continue
      fi
      ;;
    *) read -ra flags <<< "$how" ;;
  esac
  build "mutant$m" proposed proposed "$tcpc" "$work/libmbedtls-plain.a" -O1 "${flags[@]}"
  rc=0
  timeout -k 5 "$RUN_TIMEOUT_S" "$work/mutant$m" "$work/fixtures" \
    > "$work/mutant$m.log" 2>&1 || rc=$?
  if [ "$rc" -eq 0 ]; then
    echo "FAIL mutant $m was not caught"; status=1
  elif grep -q "^FAIL \[proposed\] $expect" "$work/mutant$m.log"; then
    echo "ok   mutant $m caught by: $expect"
  else
    grep '^FAIL ' "$work/mutant$m.log" || tail -n 20 "$work/mutant$m.log"
    echo "FAIL mutant $m failed elsewhere (exit $rc)"; status=1
  fi
done

if [ "$status" -eq 0 ]; then
  echo "pools host tests: ok"
fi
exit "$status"
