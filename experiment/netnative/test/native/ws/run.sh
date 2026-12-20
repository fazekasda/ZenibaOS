#!/usr/bin/env bash
# N72: build and run the WebSocket server binding host test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree> <work directory>
#
# Needs rustc, make, perl and a C compiler on PATH. Builds one static library
# from ws_bridge.rs and the unchanged N65 parser, N66 reply writer, N67 session
# scheduler, N69 handshake, N70 frame reader, N71 output and the thin
# ffi/http_server.rs and ffi/ws.rs, builds the pinned MicroPython unix port
# (variant zeniba-netws, AddressSanitizer and UBSan) with znet_http_server.c,
# znet_ws.c, modznet.c (ZNET_WITH_WS and ZNET_WITH_HTTP_SERVER), zeniba_ops.c,
# zeniba_net_ops.c and the _zhtest runtime/transport model, runs test_ws.py,
# then plants each mutant below in place in the stable runtime copy, rebuilds
# only what changed, restores the original and requires the named case to fail
# it. Writes only below the work directory.
set -euo pipefail

root=$1
mpy=$2
work=$3
here=$(cd "$(dirname "$0")" && pwd)
rs=$root/firmware/src/net
runtime=$root/firmware/runtime
variant=zeniba-netws
jobs=${JOBS:-4}

# Each mutant: the file, the case that must catch it, then a perl substitution
# on the copy. Every mutant must apply.
mutants=(
  # Leftover bytes after the request head are dropped at upgrade.
  'znet_http_server.c|leftover_frame_bytes|s/    p->ws = accepted;/    p->ws = accepted;\n    p->in_len = 0;/'
  # Every peer uses the first peer's WebSocket state (shared queue).
  'ws.rs|four_peers_echo|s/    let s = ws\.slots\.get_mut\(slot as usize\)\.ok_or\(E_INVAL\)\?;/    let s = ws.slots.get_mut(0).ok_or(E_INVAL)?;/'
  # The FFI stale peer generation check is removed, so an old Peer writes to a reused slot.
  'ws.rs|stale_sends|s/    if !s\.active \|\| s\.service != service \|\| s\.generation != generation \{/    if !s.active || s.service != service {/'
  # A stalled peer never reaches its deadline.
  'ws.rs|slow_reader_isolation|s/            if s\.stall_ms != 0 && now\.wrapping_sub\(since\) >= s\.stall_ms \{\n                return 2;\n            \}/            if s.stall_ms != 0 \&\& now.wrapping_sub(since) >= s.stall_ms {\n                return 0;\n            }/'
  # The accept value is wrong.
  'ws.rs|rfc6455_handshake|s/            Ok\(accepted\) => \{/            Ok(accepted) => {\n                let mut accepted = accepted;\n                accepted.accept[0] ^= 1;/'
  # Client frames are not required to be masked.
  'frame.rs|unmasked_frame_closes_1002|s/        if byte & 0x80 == 0 \{/        if false \&\& byte \& 0x80 == 0 {/'
  # Invalid UTF-8 closes with 1002 instead of 1007.
  'frame.rs|fragmented_utf8_and_invalid|s/            Self::InvalidUtf8 => 1007,/            Self::InvalidUtf8 => 1002,/'
  # Ping is not answered natively.
  'ws.rs|ping_pong_native|s/                        let _ = output\.pong\(&ping\[\.\.ping_len\]\);/                        let _ = ping_len;/'
  # The close deadline never expires.
  'output.rs|close_handshake_and_deadline|s/            \} else if now\.wrapping_sub\(deadline\) as i32 >= 0 \{/            } else if false \&\& now.wrapping_sub(deadline) as i32 >= 0 {/'
  # Non-GET requests are accepted.
  'upgrade.rs|failed_upgrades|s/    if parser\.method\(\) != Some\(Method::Get\) \{/    if false \&\& parser.method() != Some(Method::Get) {/'
  # Server.close tears down upgraded peers without CLOSED events.
  'znet_http_server.c|server_close_closed_events|s/            p->server_generation == self->generation\) \{\n            peer_request_abort_mode_locked\(p, emit_closed\);/            p->server_generation == self->generation) {\n            peer_request_abort_mode_locked(p, false);/'
  # A peer close frame gets no close reply.
  'ws.rs|close_handshake_and_deadline|s/                        let _ = output\.peer_close\(close_code, now\);/                        let _ = close_code;/'
  # No peer CLOSED event is queued when the peer is aborted.
  'znet_ws.c|slow_reader_isolation|s/        if \(emit_closed\) \{/        if (false \&\& emit_closed) {/'
  # A 2048-byte binary send is refused by an off-by-one C limit check.
  'znet_ws.c|message_limit_2048|s/    if \(buf\.len > ZNWS_MESSAGE_MAX\) \{/    if (buf.len >= ZNWS_MESSAGE_MAX) {/'
  # The C payload copy truncates an exact 2048-byte message.
  'znet_ws.c|message_limit_2048|s/    event->len = \(uint16_t\)len;/    event->len = (uint16_t)(len == ZNWS_MESSAGE_MAX ? len - 1 : len);/'
  # The upgrade commit counts an extra accepted peer/PCB for the upgrade.
  'znet_http_server.c|upgrade_reuses_slot|s/    p->ws = accepted;/    p->ws = accepted;\n    if (accepted) {\n        stats.accepted++;\n        stats.peers_open++;\n    }/'
  # CLOSED control is dropped after eight pending closed events even with an
  # empty data queue (no data victim).
  'znet_ws.c|control_full_closed|s/            if \(closed_push_locked\(st->owner_slot, &ev, source\)\) \{/            if (ws_closed_q[st->owner_slot].count < 8 \&\& closed_push_locked(st->owner_slot, \&ev, source)) {/'
  # The fast path re-signals on a stale peer's pending WRITABLE.
  'znet_ws.c|stale_event_resignal|s/        if \(st->active && st->owner_slot == slot && st->owner_generation == generation &&\n            st->writable_pending && st->obj != MP_OBJ_NULL\) \{\n            return true;/        if (st->active \&\& st->owner_slot == slot \&\& true \&\&\n            st->writable_pending \&\& st->obj != MP_OBJ_NULL) {\n            return true;/'
  # Dropping a live Peer finaliser does not abort its transport.
  'znet_ws.c|peer_finaliser|s/            if \(!znht_ws_peer_abort_request_locked\(service, slot, gen, false\)\) \{\n                \(void\)znws_peer_abort_locked\(service, slot, gen, false\);\n            \}/            (void)service;\n            (void)slot;\n            (void)gen;/'
  # The orphan listener fallback does not retain the token in a free entry.
  'znet_http_server.c|orphan_listener_fallback|s/        orphan_listener_count\+\+;\n        return true;\n    \}\n    for \(uint8_t i = 0; i < ZNHT_MAX_SERVERS; \+\+i\) \{\n        if \(!servers\[i\]\.used\) \{/        orphan_listener_count++;\n        return true;\n    }\n    for (uint8_t i = 0; i < ZNHT_MAX_SERVERS; ++i) {\n        if (false \&\& !servers[i].used) {/'
  # Rollback drops the oldest WS event requeued after a MemoryError.
  'znet_ws.c|append_fail_mixed|s/            for \(uint32_t k = done_n; k > 0; --k\) \{/            for (uint32_t k = done_n; k > 1; --k) {/'
  # A WS MemoryError leaves already appended HTTP events un-requeued.
  'modznet.c|append_fail_mixed|s/        znht_append_events_rollback\(slot, generation\);/        (void)slot;/'
  # A cross-core owner stop in the allocation gap still appends the popped event.
  'znet_ws.c|append_reentry|s/            valid = same_epoch;/            valid = true;/'
  # A full queue or payload pool aborts the peer instead of backpressuring.
  'znet_ws.c|read_backpressure|s/    if \(\(uint32_t\)q->count \+ q->reserved >= ZNWS_EVENTS_MAX \|\|\n        !payload_can_alloc_locked\(ZNWS_MESSAGE_MAX\)\) \{/    if (false \&\& ((uint32_t)q->count + q->reserved >= ZNWS_EVENTS_MAX ||\n        !payload_can_alloc_locked(ZNWS_MESSAGE_MAX))) {/'
  # A blocked 101 flush never reaches the WS deadline check.
  'znet_http_server.c|blocked_101_stall_and_close|s/    int32_t deadline = znws_check_locked\(service, pslot, pgen, now\);\n    if \(deadline != 0\) \{/    int32_t deadline = znws_check_locked(service, pslot, pgen, now);\n    if (false \&\& deadline != 0) {/'
  # WS capacity is not checked before the 101 commits.
  'znet_ws.c|upgrade_capacity_refusal|s/    int32_t cap = open_capacity_locked\(key\.peer_slot, key\.server_slot, key\.owner_slot\);\n    if \(cap != 0\) \{/    int32_t cap = open_capacity_locked(key.peer_slot, key.server_slot, key.owner_slot);\n    if (false \&\& cap != 0) {/'
  # Upgrade admission ignores a full payload pool.
  'znet_ws.c|upgrade_capacity_refusal|s/    if \(!payload_can_alloc_locked\(ZNWS_MESSAGE_MAX\)\) \{\n        return ZNWS_E_FULL;\n    \}/    if (false \&\& !payload_can_alloc_locked(ZNWS_MESSAGE_MAX)) {\n        return ZNWS_E_FULL;\n    }/'
)

mkdir -p "$work"

rules() { # output dir, directory with the Rust sources
  rm -rf "$1"
  mkdir -p "$1/net/http" "$1/net/ws" "$1/net/ffi"
  cp "$here/ws_bridge.rs" "$1/ws_bridge.rs"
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
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant \
    USER_C_MODULES="$here/usermod" ZENIBA_WS_LIB="$2" \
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
restore_runtime() { # file name
  cp -f "$runtime/$1" "$work/runtime/$1"
}

status=0
runtime_copy "$work/runtime"
build "$work/runtime" "$work/rules/libws.a"
echo "ok   unix port built"

# The znet module entries of the HTTP client, HTTP server and WebSocket server
# compile together.
if ! cc -fsyntax-only -std=gnu11 -DZNET_WITH_HTTP -DZNET_WITH_WS -DZNET_WITH_HTTP_SERVER \
  -I"$work/mp" -I"$work/mp/ports/unix" -I"$work/mp/ports/unix/variants/$variant" \
  -I"$work/mp/py" -I"$work/mp/extmod" -I"$work/mp/shared" \
  -I"$work/mp/ports/unix/build-$variant" -I"$runtime" -I"$root/firmware/net" \
  "$runtime/modznet.c" > "$work/dual-compile.log" 2>&1; then
  cat "$work/dual-compile.log"
  echo "FAIL modznet.c compile with HTTP and WS flags"
  exit 1
fi
echo "ok   modznet.c compiles with ZNET_WITH_HTTP, ZNET_WITH_HTTP_SERVER and ZNET_WITH_WS"

# There is no outbound WebSocket client in the server binding or its FFI.
if grep -nE 'znx_ws_connect|ws_client|WebSocketClient|znx_tcp_connect|znx_http_client' \
  "$runtime/znet_ws.c" "$runtime/znet_ws.h" "$rs/ffi/ws.rs" > "$work/client-grep.log"; then
  cat "$work/client-grep.log"
  echo "FAIL an outbound WebSocket client symbol is present"
  exit 1
fi
echo "ok   no outbound WebSocket client"

run_test() { # output file
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 600 "$exe" "$here/test_ws.py" > "$1" 2>&1
}
rc=0
run_test "$work/test-log" || rc=$?
cat "$work/test-log"
if [ "$rc" -ne 0 ]; then echo "FAIL test run (exit $rc)"; exit 1; fi
echo "ok   test run (status 0)"

if [ -n "${NO_MUTANTS:-}" ]; then
  exit 0
fi

n=0
for entry in "${mutants[@]}"; do
  n=$((n+1))
  IFS='|' read -r file expect edit <<< "$entry"
  lib=$work/rules/libws.a
  is_c=0
  if [ "$file" = znet_http_server.c ] || [ "$file" = znet_ws.c ] || [ "$file" = modznet.c ]; then
    # C mutants are planted in the ONE stable runtime directory in place,
    # rebuilt, run, and the original file is always restored afterwards.
    is_c=1
    cp -f "$runtime/$file" "$work/runtime/$file"
    perl -0pi -e "$edit" "$work/runtime/$file"
    if cmp -s "$runtime/$file" "$work/runtime/$file"; then echo "FAIL mutant $n did not apply"; status=1; continue; fi
    if ! build "$work/runtime" "$lib"; then
      restore_runtime "$file"
      echo "FAIL mutant $n does not build"
      status=1
      continue
    fi
  else
    mkdir -p "$work/rs$n"
    cp -R "$rs"/*.rs "$rs"/http "$rs"/ws "$rs"/ffi "$work/rs$n/"
    chmod -R u+w "$work/rs$n"
    case "$file" in
      ws.rs) rel="ffi/ws.rs" ;;
      upgrade.rs|frame.rs|output.rs|digest.rs) rel="ws/$file" ;;
      http_server.rs) rel="ffi/http_server.rs" ;;
      *) echo "FAIL mutant $n unknown Rust file $file"; status=1; continue ;;
    esac
    perl -0pi -e "$edit" "$work/rs$n/$rel"
    if cmp -s "$rs/$rel" "$work/rs$n/$rel"; then echo "FAIL mutant $n did not apply"; status=1; continue; fi
    rules "$work/rules$n" "$work/rs$n"
    lib=$work/rules$n/libws.a
    rm -f "$exe"
    if ! build "$work/runtime" "$lib"; then echo "FAIL mutant $n does not build"; status=1; continue; fi
  fi
  rc=0
  run_test "$work/mutant$n.log" || rc=$?
  if [ "$is_c" -eq 1 ]; then
    restore_runtime "$file"
  fi
  if [ "$rc" -eq 0 ]; then
    echo "FAIL mutant $n was not caught"; status=1
  elif grep -q "^FAIL $expect\$" "$work/mutant$n.log"; then
    echo "ok   mutant $n caught by: $expect"
  else
    grep -A3 '^FAIL' "$work/mutant$n.log" || tail -n 20 "$work/mutant$n.log"
    echo "FAIL mutant $n failed elsewhere (exit $rc)"; status=1
  fi
done

if [ "$status" -eq 0 ]; then
  echo "ws server host tests: ok"
fi
exit "$status"
