#!/usr/bin/env bash
# N68: build and run the HTTP server binding host test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree> <work directory>
#
# Needs rustc, make, perl and a C compiler on PATH. Builds one static library
# from http_bridge.rs and the unchanged N65 parser, N66 reply writer, N67
# session scheduler and ffi/http_server.rs, builds the pinned MicroPython unix port
# (variant zeniba-nethttp, AddressSanitizer and UBSan) with znet_http_server.c,
# modznet.c (ZNET_WITH_HTTP_SERVER), zeniba_ops.c, zeniba_net_ops.c and the
# _zhtest runtime/transport model, runs test_http_server.py, then plants each
# mutant below in place in the stable runtime copy, rebuilds only what changed,
# restores the original and requires the named case to fail it. Writes only
# below the work directory.
set -euo pipefail

root=$1
mpy=$2
work=$3
here=$(cd "$(dirname "$0")" && pwd)
rs=$root/firmware/src/net
runtime=$root/firmware/runtime
variant=zeniba-nethttp
jobs=${JOBS:-4}

# Each mutant: the file, the case that must catch it, then a perl substitution
# on the copy. Every mutant must apply.
mutants=(
  # The watch is not signalled when an HTTP event is queued.
  'znet_http_server.c|design_example|s/    if \(zno_watching\(slot, generation, &handle\)\) \{\n        \(void\)zo_signal\(handle\);\n    \}/    (void)handle;/'
  # The headers of reply() never reach the head.
  'http_server.rs|reply_headers|s/headers: &pairs\[\.\.count\],/headers: \&[],/'
  # A pair of three items is taken for a header.
  'znet_http_server.c|reply_headers|s/if \(n != 2\) \{/if (n < 2) {/'
  # A request head is marked so its REQUEST event is dropped.
  'znet_http_server.c|method_path_headers_and_body|s/            p->request_sequence = ev->sequence;\n            p->has_request = true;/            p->request_sequence = ev->sequence;\n            p->has_request = false;/'
  # readinto copies the same first body bytes over and over.
  'znet_http_server.c|method_path_headers_and_body|s/            if \(p->body_read >= p->body_len\) \{\n                p->body_len = 0;\n                p->body_read = 0;\n            \} else if \(p->body_read > 0\) \{\n                memmove\(p->body, p->body \+ p->body_read, p->body_len - p->body_read\);\n                p->body_len -= p->body_read;\n                p->body_read = 0;\n            \}/            p->body_read = 0;/'
  # readinto returns 0 instead of None before any body byte is ready.
  'znet_http_server.c|method_path_headers_and_body|s/    \} else \{\n        p->read_waiting = true;\n        none = true;\n        step_pending = true;\n    \}/    } else {\n        value = 0;\n        p->read_waiting = true;\n        step_pending = true;\n    }/'
  # A body split across receives overwrites the earlier decoded bytes.
  'znet_http_server.c|method_path_headers_and_body|s/p->body_len \+= got\.body_written;/p->body_len = got.body_written;/'
  # The path includes the query string.
  'http_server.rs|method_path_headers_and_body|s/let Some\(path\) = parser\.path\(\) else/let Some(path) = parser.target() else/'
  # Header lookup ignores the requested name and always returns Host.
  'http_server.rs|method_path_headers_and_body|s/match parser\.header\(name\)/match parser.header(b"Host")/'
  # A length-declared reply is not marked streamed, so write() is refused.
  'znet_http_server.c|replies_head_and_bodyless|s/p->request_declared = declared;/p->request_declared = false;/'
  # A short transport write discards the rest of the pending head or body.
  'znet_http_server.c|replies_head_and_bodyless|s/uint32_t took = \(uint32_t\)n;/uint32_t took = p->tx_len;/'
  # Bodyless statuses accept a body.
  'reply.rs|replies_head_and_bodyless|s/if self\.bodyless\(\) && self\.body\.length\(\) != 0 \{/if false && self.bodyless() \&\& self.body.length() != 0 \{/'
  # A replied request is still treated as live for metadata calls.
  'znet_http_server.c|replies_head_and_bodyless|s/\} else if \(p->request_replied \|\| p->request_finished\) \{/} else if (p->request_finished) {/'
  # An explicit empty content_type is silently accepted.
  'znet_http_server.c|replies_head_and_bodyless|s/        if \(ctype_len == 0\) \{\n            mp_raise_ValueError\(MP_ERROR_TEXT\("empty content type"\)\);\n        \}/        (void)ctype_len;/'
  # A malformed request emits REQUEST instead of Rejected.
  'http_server.rs|malformed_request|s/Some\(Event::Rejected \{ request, status \}\) => ZEvent \{\n            kind: 3,/Some(Event::Rejected { request, status }) => ZEvent {\n            kind: 2,/'
  # Rejected requests are not counted.
  'znet_http_server.c|malformed_request|s/stats\.rejected\+\+;/stats.rejected += 0;/'
  # Every accepted connection tries the transient class, so four peers fail.
  'znet_http_server.c|method_path_headers_and_body|s/if \(server_count_durable_locked\(server_index, srv->generation\) < \(int32_t\)srv->clients\) \{/if (server_count_durable_locked(server_index, srv->generation) < 0) {/'
  # The transient slot beyond the durable peers is never used.
  'znet_http_server.c|concurrency_and_transient|s/    if \(class == 0\) \{\n        opened = znx_http_server_open\(service_gen, 2, now, &ps, &pg\);/    if (0) {\n        opened = znx_http_server_open(service_gen, 2, now, \&ps, \&pg);/'
  # The TCP close callback does not retire the peer.
  'znet_http_server.c|stale_generations_and_peer_close|s/        peer_finalize_locked\(p, &ops\);/        (void)p;/'
  # Request.close() leaves the peer live.
  'znet_http_server.c|stale_generations_and_peer_close|s/    peer_t \*p = request_peer_locked\(self, REQ_CLOSE\);\n    if \(p == NULL\) \{\n        unlock_state\(s\);\n        mp_raise_OSError\(MP_EBADF\);\n    \}\n    peer_request_abort_locked\(p\);/    peer_t *p = request_peer_locked(self, REQ_CLOSE);\n    if (p == NULL) {\n        unlock_state(s);\n        mp_raise_OSError(MP_EBADF);\n    }\n    (void)p;/'
  # Server close leaves its peers of the service open.
  'znet_http_server.c|server_close_frees_peers|s/if \(p->used && p->server_slot == \(int8_t\)self->server_slot &&/if (0 \&\& p->used \&\& p->server_slot == (int8_t)self->server_slot \&\&/'
  # Server close never queues CLOSED.
  'znet_http_server.c|design_example|s/            if \(queue_push_locked\(&ev\)\) \{\n                entry->close_pending = true;\n                server_root_refresh_locked\(index\);\n                wake_add\(wake, self->slot, self->owner_generation\);\n                return;\n            \}/            if (0) {\n                entry->close_pending = true;\n                server_root_refresh_locked(index);\n                wake_add(wake, self->slot, self->owner_generation);\n                return;\n            }/'
  # CLOSED event carries the wrong value.
  'znet_http_server.c|server_close_frees_peers|s/make_record\(source, ZNHT_EVENT_CLOSED, mp_const_none\)/make_record(source, ZNHT_EVENT_CLOSED, mp_const_true)/'
  # clients=0 is accepted.
  'znet_http_server.c|arguments_and_lifecycle|s/if \(clients < 1 \|\| clients > 4\) \{/if (clients > 4) {/'
  # A port already in use reports EIO instead of EADDRINUSE.
  'znet_http_server.c|arguments_and_lifecycle|s/        if \(rc == ZNHT_T_BUSY\) \{\n            mp_raise_OSError\(MP_EADDRINUSE\);\n        \}/        if (rc == ZNHT_T_BUSY) {\n            mp_raise_OSError(MP_EIO);\n        }/'
  # A foreign instance may close the server.
  'znet_http_server.c|arguments_and_lifecycle|s/static mp_obj_t server_close\(mp_obj_t self_in\) \{\n    http_server_t \*self = server_ptr\(self_in\);\n    if \(!owner_ok\(self->slot, self->owner_generation\)\) \{\n        mp_raise_OSError\(MP_EBADF\);\n    \}/static mp_obj_t server_close(mp_obj_t self_in) {\n    http_server_t *self = server_ptr(self_in);/'
  # znet.events skips the zero-room HTTP append, so a full batch does not
  # re-signal a pending REQUEST.
  'modznet.c|events_overflow_and_resignal|s/        \(void\)znht_append_events\(slot, generation, list, used < \(uint32_t\)limit \? \(uint32_t\)limit - used : 0u\);/        if (used < (uint32_t)limit) {\n            (void)znht_append_events(slot, generation, list, (uint32_t)limit - used);\n        }/'
  # A dropped unreplied Request finaliser leaves its peer live.
  'znet_http_server.c|streamed_close_and_finalisers|s/    peer_t \*p = request_peer_locked\(self, REQ_CLOSE\);\n    if \(p != NULL\) \{\n        peer_request_abort_locked\(p\);\n    \}/    peer_t *p = request_peer_locked(self, REQ_CLOSE);\n    if (p != NULL) {\n        (void)p;\n    }/'
  # Request.close() refuses a live length-declared reply.
  'znet_http_server.c|streamed_close_and_finalisers|s/        if \(p->request_replied && !p->request_declared\) \{\n            return NULL;\n        \}/        if (p->request_replied) {\n            return NULL;\n        }/'
  # The port lock stays held across the transport recv callback.
  'znet_http_server.c|cross_core_interleave|s/            uint8_t tmp\[ZNHT_READ_STEP\];\n            p->io_inflight = true;\n            unlock_state\(s\);\n            int32_t got = tr->recv\(ctx, conn, tmp, ZNHT_READ_STEP\);/            uint8_t tmp[ZNHT_READ_STEP];\n            p->io_inflight = true;\n            int32_t got = tr->recv(ctx, conn, tmp, ZNHT_READ_STEP);/'
  # The event queue is unbounded: overflow is not counted or refused.
  'znet_http_server.c|events_overflow_and_resignal|s/    if \(q->count \+ q->reserved >= ZNHT_EVENTS_MAX\) \{\n        stats.events_dropped\+\+;\n        return false;\n    \}/    if (0) {\n        stats.events_dropped++;\n        return false;\n    }/'
  # A dropped open Server finaliser does not close its listener or peers.
  'znet_http_server.c|streamed_close_and_finalisers|s/    server_close_locked\(self, false, NULL\);/    (void)self;/'
  # The stale peer generation check is removed, so an old Request matches a reused slot.
  'znet_http_server.c|peer_slot_reuse|s/    if \(!p->used \|\| p->peer_generation != generation\) \{/    if (!p->used) {/'
  # The transmit epoch check is skipped on a requested close, so a send result is applied after an abort.
  'znet_http_server.c|transport_reentry|s/    if \(p->tx_epoch != epoch\) \{/    if (p->tx_epoch != epoch \&\& !p->close_requested) {/'
  # A full body buffer discards its bytes instead of pausing receive.
  'znet_http_server.c|body_backpressure_and_chunked|s/            if \(state == 1 && room == 0\) \{\n                break;\n            \}/            if (state == 1 && room == 0) {\n                p->body_len = 0;\n                p->body_read = 0;\n                break;\n            }/'
  # readinto ignores its explicit short-read n limit.
  'znet_http_server.c|body_backpressure_and_chunked|s/        if \(\(size_t\)n < cap\) \{\n            cap = \(size_t\)n;\n        \}/        if (0) {\n            cap = (size_t)n;\n        }/'
  # The port lock calls are no-ops, so binding mutations run unlocked.
  'znet_http_server.c|lock_coverage|s/static uint32_t lock_state\(void\) \{\n    return zno_port_lock\(\);\n\}\n\nstatic void unlock_state\(uint32_t state\) \{\n    zno_port_unlock\(state\);\n\}/static uint32_t lock_state(void) {\n    return 0;\n}\n\nstatic void unlock_state(uint32_t state) {\n    (void)state;\n}/'
  # A full deferred listener-close table drops the close and leaks the listener.
  'znet_http_server.c|listener_close_overflow|s/    if \(pending_listener_count >= ZNHT_PENDING_LISTENERS\) \{\n        return false;\n    \}/    if (pending_listener_count >= ZNHT_PENDING_LISTENERS) {\n        return true;\n    }/'
  # A failed record build drops events already appended earlier in the batch.
  'znet_http_server.c|events_requeue_on_raise|s/            for \(uint32_t i = done_n; i > 0; --i\) \{\n                if \(!queue_requeue_front_locked\(slot, &done\[i - 1\]\.ev\)\) \{\n                    stats\.bad_result\+\+;\n                \}\n            \}/            for (uint32_t i = done_n; i > done_n; --i) {\n                if (!queue_requeue_front_locked(slot, \&done[i - 1].ev)) {\n                    stats.bad_result++;\n                }\n            }/'
  # A concurrent fill can take a reserved event slot, so requeue drops events.
  'znet_http_server.c|events_requeue_on_raise|s/    if \(q->count \+ q->reserved >= ZNHT_EVENTS_MAX\) \{/    if (q->count >= ZNHT_EVENTS_MAX) {/'
  # The still_ours failure path drops the freshly opened listener token.
  'znet_http_server.c|listener_close_orphan|s/            bool retained = retain_orphan_listener_locked\(svc, ctx, listener\);/            bool retained = retain_orphan_listener_locked(svc, ctx, listener) \&\& false;/'
  # A server at its limit takes a durable session it has no right to.
  'znet_http_server.c|concurrency_and_transient|s/durable < \(int32_t\)ZNHT_MAX_DURABLE &&\n        server_count_durable_locked\(server_index, srv->generation\) < \(int32_t\)srv->clients\)/durable < (int32_t)ZNHT_MAX_DURABLE)/'
)

mkdir -p "$work"

rules() { # output dir, directory with the Rust sources
  rm -rf "$1"
  mkdir -p "$1/net/http" "$1/net/ffi"
  cp "$here/http_bridge.rs" "$1/http_bridge.rs"
  for f in abi admission handles schedule; do cp "$2/$f.rs" "$1/net/"; done
  for f in server_parse reply session; do cp "$2/http/$f.rs" "$1/net/http/"; done
  cp "$2/ffi/sync.rs" "$2/ffi/http_server.rs" "$1/net/ffi/"
  chmod -R u+w "$1"
  rustc --edition 2024 --crate-type staticlib -C panic=abort -O \
    -o "$1/libhttp.a" "$1/http_bridge.rs"
}
rules "$work/rules" "$rs"
echo "ok   bridge library from session.rs, server_parse.rs and reply.rs"

if [ ! -d "$work/mp" ]; then
  cp -R --no-preserve=mode "$mpy" "$work/mp"
fi
mkdir -p "$work/mp/ports/unix/variants/$variant"
cp -R "$here/unix-variant/." "$work/mp/ports/unix/variants/$variant/"

build() { # runtime directory, bridge library
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant \
    USER_C_MODULES="$here/usermod" ZENIBA_HTTP_LIB="$2" \
    ZENIBA_RUNTIME_DIR="$1" >> "$work/build-log" 2>&1 || { cat "$work/build-log"; return 1; }
}
exe=$work/mp/ports/unix/build-$variant/micropython
runtime_copy() { # stable directory; other files stay for incremental builds
  mkdir -p "$1"
  cp -f "$runtime"/znet_http_server.[ch] "$runtime"/modznet.[ch] "$runtime"/zeniba_ops.[ch] \
    "$runtime"/zeniba_net_ops.[ch] "$runtime"/zeniba_ipc_py.h "$runtime"/zeniba_op_open.h "$1/"
  cp -f "$root/firmware/net/net_abi.h" "$1/"
  chmod -R u+w "$1"
}
restore_runtime() { # file name
  cp -f "$runtime/$1" "$work/runtime/$1"
}

status=0
runtime_copy "$work/runtime"
build "$work/runtime" "$work/rules/libhttp.a"
echo "ok   unix port built"

# The znet module entries of the HTTP client and server compile together.
if ! cc -fsyntax-only -std=gnu11 -DZNET_WITH_HTTP -DZNET_WITH_HTTP_SERVER \
  -I"$work/mp" -I"$work/mp/ports/unix" -I"$work/mp/ports/unix/variants/$variant" \
  -I"$work/mp/py" -I"$work/mp/extmod" -I"$work/mp/shared" \
  -I"$work/mp/ports/unix/build-$variant" -I"$runtime" -I"$root/firmware/net" \
  "$runtime/modznet.c" > "$work/dual-compile.log" 2>&1; then
  cat "$work/dual-compile.log"
  echo "FAIL modznet.c compile with both HTTP flags"
  exit 1
fi
echo "ok   modznet.c compiles with ZNET_WITH_HTTP and ZNET_WITH_HTTP_SERVER"

run_test() { # output file
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 600 "$exe" "$here/test_http_server.py" > "$1" 2>&1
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
  lib=$work/rules/libhttp.a
  if [ "$file" = http_server.rs ] || [ "$file" = session.rs ] || [ "$file" = server_parse.rs ] || [ "$file" = reply.rs ]; then
    mkdir -p "$work/rs$n"
    cp -R "$rs"/*.rs "$rs"/http "$rs"/ffi "$work/rs$n/"
    chmod -R u+w "$work/rs$n"
    if [ "$file" = http_server.rs ]; then
      perl -0pi -e "$edit" "$work/rs$n/ffi/http_server.rs"
      if cmp -s "$rs/ffi/http_server.rs" "$work/rs$n/ffi/http_server.rs"; then echo "FAIL mutant $n did not apply"; status=1; continue; fi
    else
      perl -0pi -e "$edit" "$work/rs$n/http/$file"
      if cmp -s "$rs/http/$file" "$work/rs$n/http/$file"; then echo "FAIL mutant $n did not apply"; status=1; continue; fi
    fi
    rules "$work/rules$n" "$work/rs$n"
    lib=$work/rules$n/libhttp.a
    rm -f "$exe"
    if ! build "$work/runtime" "$lib"; then echo "FAIL mutant $n does not build"; status=1; continue; fi
  else
    # C mutants are planted in the ONE stable runtime directory in place,
    # rebuilt, run, and the original file is always restored afterwards.
    cp -f "$runtime/$file" "$work/runtime/$file"
    perl -0pi -e "$edit" "$work/runtime/$file"
    if cmp -s "$runtime/$file" "$work/runtime/$file"; then echo "FAIL mutant $n did not apply"; status=1; continue; fi
    if ! build "$work/runtime" "$lib"; then
      restore_runtime "$file"
      echo "FAIL mutant $n does not build"
      status=1
      continue
    fi
  fi
  rc=0
  run_test "$work/mutant$n.log" || rc=$?
  if [ "$file" != http_server.rs ] && [ "$file" != session.rs ] && [ "$file" != server_parse.rs ] && [ "$file" != reply.rs ]; then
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
  echo "http server host tests: ok"
fi
exit "$status"
