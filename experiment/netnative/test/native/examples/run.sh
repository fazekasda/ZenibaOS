#!/usr/bin/env bash
# N61: build and run the example app host test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree> <work directory>
#
# Stages firmware/runtime/zeniba_loader.c with
# experiment/netnative/patches/n60-guest-resolver.patch (--fuzz=0, no image
# carries the seam), builds the pinned MicroPython unix port (variant
# zeniba-netexamples, AddressSanitizer and UBSan) with the real modznet, the
# N57/N58 socket and poll bindings over the N57 service model (zstest.c), the
# N60 resolver/DNS fixture (zngtest.c) and the N14 runtime fixture (zntest.c).
# Runs the TCP and UDP example apps through the N60 seam, then runs each mutant
# below by copying the example tree and confronting the same binary with it.
set -euo pipefail

root=$1
mpy=$2
work=$3
here=$(cd "$(dirname "$0")" && pwd)
runtime=$root/firmware/runtime
net=$root/firmware/net
patchfile=$root/experiment/netnative/patches/n60-guest-resolver.patch
variant=zeniba-netexamples
jobs=${JOBS:-4}

# Each mutant: the case that must fail, then a perl substitution on the copied
# example file named after the second bar. A blank change is an error.
mutants=(
  'tcp_echo_short_writes|examples/tcp/main.py|s/        client\["out"\] = out\[n:\]/        client["out"] = bytearray()/'
  'tcp_eagain_bound|examples/tcp/main.py|s/        if err\.args and err\.args\[0\] == EAGAIN:\n            return/        if err.args and err.args[0] == EAGAIN:\n            for _ in range(8):\n                try:\n                    client["sock"].send(out)\n                except OSError:\n                    pass\n            return/'
  'udp_unicast_and_multicast|examples/udp/main.py|s/        sock\.setsockopt\(socket\.IPPROTO_IP, socket\.IP_DROP_MEMBERSHIP, MREQ\)/        pass/'
  'tcp_idle_deadline|examples/tcp/main.py|s/        if time\.ticks_diff\(now, client\["seen"\]\) >= IDLE_MS:/        if False:/'
)

mkdir -p "$work"

# Stage a copy of the V1 loader and apply the netnative-owned seam patch; the
# patch has no effect on any image.
overlay="$work/overlay"
rm -rf "$overlay"
mkdir -p "$overlay/firmware/runtime"
cp "$runtime/zeniba_loader.c" "$runtime/zeniba_loader.h" "$overlay/firmware/runtime/"
patch -s -p1 --fuzz=0 --no-backup-if-mismatch -d "$overlay" < "$patchfile"
test -s "$overlay/firmware/runtime/znet_guest.c"
echo "ok   loader staged with the guest resolver patch"

cp -R --no-preserve=mode "$mpy" "$work/mp"
cp -R "$here/unix-variant" "$work/mp/ports/unix/variants/$variant"

build() { # runtime directory
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant \
    USER_C_MODULES="$here/usermod" ZENIBA_RUNTIME_DIR="$1" >> "$work/build-log" 2>&1 || { cat "$work/build-log"; return 1; }
}
exe=$work/mp/ports/unix/build-$variant/micropython
runtime_copy() { # directory
  rm -rf "$1"
  mkdir -p "$1"
  cp "$overlay/firmware/runtime"/zeniba_loader.[ch] "$overlay/firmware/runtime"/znet_guest.[ch] "$1/"
  cp "$runtime"/znet_socket.[ch] "$runtime"/znet_poll.[ch] "$runtime"/znet_wlan.[ch] \
    "$runtime"/znet_radio.h "$runtime"/zeniba_ipc_py.h \
    "$runtime"/zeniba_net_ops.[ch] "$runtime"/zeniba_ops.[ch] "$runtime"/zeniba_op_open.h \
    "$runtime"/modznet.[ch] "$1/"
  cp "$runtime"/tests/unix/zeniba/zltest.c "$1/"
  cp "$net"/resolver.[ch] "$net"/net_abi.h "$net"/scan.h "$net"/scan_service.h "$1/"
  chmod -R u+w "$1"
}

status=0
runtime_copy "$work/runtime"
build "$work/runtime"
echo "ok   unix port built"

mkbase() { # directory
  rm -rf "$1"
  mkdir -p "$1"
  cp -R "$root/experiment/netnative/examples" "$1/examples"
  chmod -R u+w "$1/examples"
}

run_test() { # examples base, output file
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 600 "$exe" "$here/test_examples.py" "$1" > "$2" 2>&1
}

mkbase "$work/base"
rc=0
run_test "$work/base/examples" "$work/test-log" || rc=$?
cat "$work/test-log"
if [ "$rc" -ne 0 ]; then echo "FAIL test run (exit $rc)"; exit 1; fi
echo "ok   test run (status 0)"

if [ -n "${NO_MUTANTS:-}" ]; then
  exit 0
fi

for m in $(seq 1 "${#mutants[@]}"); do
  IFS='|' read -r expect file edit <<< "${mutants[m-1]}"
  mkbase "$work/mutant$m"
  path="$work/mutant$m/$file"
  perl -0pi -e "$edit" "$path"
  if cmp -s "$work/base/$file" "$path"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  rc=0
  run_test "$work/mutant$m/examples" "$work/mutant$m.log" || rc=$?
  if [ "$rc" -eq 0 ]; then
    echo "FAIL mutant $m was not caught"; cat "$work/mutant$m.log"; status=1
  elif grep -q "^FAIL $expect:" "$work/mutant$m.log"; then
    echo "ok   mutant $m caught by: $expect"
  else
    grep -A3 '^FAIL' "$work/mutant$m.log" || tail -n 20 "$work/mutant$m.log"
    echo "FAIL mutant $m failed elsewhere (exit $rc)"; status=1
  fi
done

if [ "$status" -eq 0 ]; then
  echo "examples host tests: ok"
fi
exit "$status"
