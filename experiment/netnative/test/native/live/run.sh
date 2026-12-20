#!/usr/bin/env bash
# N73: build and run the live WebSocket example host test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree> <work directory>
#
# Builds one static library from the real N65 to N71 Rust rules and the thin
# ffi/http_server.rs and ffi/ws.rs, builds the pinned MicroPython unix port
# (variant zeniba-netlive, AddressSanitizer and UBSan) with znet_http_server.c,
# znet_ws.c, modznet.c (ZNET_WITH_WS and ZNET_WITH_HTTP_SERVER), zeniba_ops.c,
# zeniba_net_ops.c and the shared N72 _zhtest scripted transport model, runs
# the live example app (examples/live/main.py) over real HTTP/1.1 and RFC 6455
# wire peers, then plants each mutant below in place in the stable example
# copy, restores the original and requires the named case to fail it. Writes
# only below the work directory.
set -euo pipefail

root=$1
mpy=$2
work=$3
here=$(cd "$(dirname "$0")" && pwd)
rs=$root/firmware/src/net
runtime=$root/firmware/runtime
wsfixture=$root/experiment/netnative/test/native/ws
example=$root/experiment/netnative/examples/live/main.py
variant=zeniba-netlive
jobs=${JOBS:-4}

# Each mutant: the case that must catch it, then a perl substitution on the
# stable copy of examples/live/main.py. Every mutant must apply.
mutants=(
  # Unsent tail is dropped on EAGAIN instead of kept for WRITABLE.
  'burst_ordered_echo|s/        if code == EAGAIN:\n            return/        if code == EAGAIN:\n            del q[:]\n            st["bytes"] = 0\n            return/'
  # EAGAIN spins in a bounded retry loop before returning; the pending tail is
  # kept, so only the deterministic send-attempt bound in the backpressure case
  # catches it.
  'eagain_backpressure|s/        if code == EAGAIN:\n            return/        if code == EAGAIN:\n            for _ in range(150000):\n                try:\n                    send_frame(peer, kind, data)\n                except OSError:\n                    pass\n            return/'
  # Fifth peer evicts the oldest instead of getting the bounded 503 refusal.
  'fifth_peer_refused|s/    if len\(S\["peers"\]\) >= MAX_CLIENTS:\n        try:\n            req\.reply\(503, b"", content_type=None\)\n        except OSError:\n            pass\n        return/    if len(S["peers"]) >= MAX_CLIENTS:\n        close_peer(S["peers"].pop(0))/'
  # Origin policy skipped: bad and missing Origin still reach the upgrade.
  'origin_route_refused|s/    if origin is None or origin not in allowed:/    if False:/; s/origin=allowed/origin=None/'
  # Periodic tick is never broadcast.
  'slow_reader_isolation|s/    for st in list\(S\["peers"\]\):/    for st in []:/'
  # Text and binary echo kinds are swapped.
  'text_binary_echo|s/    if kind == "text":\n        peer.send_text\(data\)\n    else:\n        peer.send_bytes\(data\)/    if kind == "text":\n        peer.send_bytes(data)\n    else:\n        peer.send_text(data)/'
  # A closed peer is not removed from the peer list on reconnect.
  'reconnect_after_close|s/def remove_peer\(peer\):\n    for i, st in enumerate\(S\["peers"\]\):\n        if st\["peer"\] is peer:\n            del S\["peers"\]\[i\]\n            return/def remove_peer(peer):\n    return/'
  # Teardown leaves the server and its peers open on stop.
  'clean_teardown_on_stop|s/    if srv is not None:\n        try:\n            srv.close\(\)\n        except OSError:\n            pass/    if False:\n        pass/'
)

mkdir -p "$work"

rules() { # output dir, directory with the Rust sources
  rm -rf "$1"
  mkdir -p "$1/net/http" "$1/net/ws" "$1/net/ffi"
  cp "$wsfixture/ws_bridge.rs" "$1/ws_bridge.rs"
  for f in abi admission handles schedule; do cp "$2/$f.rs" "$1/net/"; done
  for f in server_parse reply session; do cp "$2/http/$f.rs" "$1/net/http/"; done
  for f in digest frame output upgrade; do cp "$2/ws/$f.rs" "$1/net/ws/"; done
  cp "$2/ffi/sync.rs" "$2/ffi/http_server.rs" "$2/ffi/ws.rs" "$1/net/ffi/"
  chmod -R u+w "$1"
  rustc --edition 2024 --crate-type staticlib -C panic=abort -O \
    -o "$1/libws.a" "$1/ws_bridge.rs"
}
rules "$work/rules" "$rs"
echo "ok   bridge library from session.rs, server_parse.rs, reply.rs, ws/*.rs and ffi"

if [ ! -d "$work/mp" ]; then
  cp -R --no-preserve=mode "$mpy" "$work/mp"
fi
mkdir -p "$work/mp/ports/unix/variants/$variant"
cp -R "$here/unix-variant/." "$work/mp/ports/unix/variants/$variant/"

build() { # runtime directory, bridge library
  rm -f "$work/mp/ports/unix/build-$variant/genhdr/qstr.i.last"
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant \
    USER_C_MODULES="$wsfixture/usermod" ZENIBA_WS_LIB="$2" \
    ZENIBA_RUNTIME_DIR="$1" >> "$work/build-log" 2>&1 || { cat "$work/build-log"; return 1; }
}
exe=$work/mp/ports/unix/build-$variant/micropython
runtime_copy() { # stable directory; other files stay for incremental builds
  mkdir -p "$1"
  cp -f "$runtime"/znet_http_server.[ch] "$runtime"/znet_ws.[ch] "$runtime"/modznet.[ch] \
    "$runtime"/zeniba_ops.[ch] "$runtime"/zeniba_net_ops.[ch] "$runtime"/zeniba_ipc_py.h \
    "$runtime"/zeniba_op_open.h "$1/"
  cp -f "$root/firmware/net/net_abi.h" "$1/"
  chmod -R u+w "$1"
}

status=0
runtime_copy "$work/runtime"
build "$work/runtime" "$work/rules/libws.a"
echo "ok   unix port built"

mkdir -p "$work/live"
cp -f "$example" "$work/live/main.py"

run_test() { # example directory, output file
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 600 \
    "$exe" "$here/test_live.py" "$1" "$here/fixture" > "$2" 2>&1
}

rc=0
run_test "$work/live" "$work/test-log" || rc=$?
cat "$work/test-log"
if [ "$rc" -ne 0 ]; then echo "FAIL test run (exit $rc)"; exit 1; fi
echo "ok   test run (status 0)"

if [ -n "${NO_MUTANTS:-}" ]; then
  exit 0
fi

n=0
for entry in "${mutants[@]}"; do
  n=$((n+1))
  IFS='|' read -r expect edit <<< "$entry"
  cp -f "$example" "$work/live/main.py"
  perl -0pi -e "$edit" "$work/live/main.py"
  if cmp -s "$example" "$work/live/main.py"; then
    echo "FAIL mutant $n did not apply"
    cp -f "$example" "$work/live/main.py"
    status=1
    continue
  fi
  rc=0
  run_test "$work/live" "$work/mutant$n.log" || rc=$?
  cp -f "$example" "$work/live/main.py"
  if [ "$rc" -eq 0 ]; then
    echo "FAIL mutant $n was not caught"
    cat "$work/mutant$n.log"
    status=1
  elif grep -q "^FAIL $expect:" "$work/mutant$n.log"; then
    echo "ok   mutant $n caught by: $expect"
  else
    grep -A3 '^FAIL' "$work/mutant$n.log" || tail -n 20 "$work/mutant$n.log"
    echo "FAIL mutant $n failed elsewhere (exit $rc)"
    status=1
  fi
done

if ! cmp -s "$example" "$work/live/main.py"; then
  echo "FAIL example copy was not restored"
  status=1
fi

if [ "$status" -eq 0 ]; then
  echo "live example host tests: ok"
fi
exit "$status"
