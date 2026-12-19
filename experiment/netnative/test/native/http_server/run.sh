#!/usr/bin/env bash
# N68: build and run the HTTP server binding host test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree> <work directory>
#
# Needs rustc, make, perl and a C compiler on PATH. Builds one static library
# from http_bridge.rs and the unchanged N65 parser, N66 reply writer, N67
# session scheduler and ffi/http.rs, builds the pinned MicroPython unix port
# (variant zeniba-nethttp, AddressSanitizer and UBSan) with znet_http_server.c,
# modznet.c (ZNET_WITH_HTTP_SERVER), zeniba_ops.c, zeniba_net_ops.c and the
# _zhtest runtime/transport model, runs test_http_server.py, then plants each
# mutant below into a copy of the named source, rebuilds only what changed and
# requires the named case to fail it. Writes only below the work directory.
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
  # A completed request is never marked so its event is dropped.
  'znet_http_server.c|design_example|s/            p->request_sequence = ev->sequence;\n            p->has_request = true;/            p->request_sequence = ev->sequence;\n            p->has_request = false;/'
  # readinto copies the first body bytes over and over.
  'znet_http_server.c|method_path_headers_and_body|s/&body_store\[self->peer_slot\]\[p->body_read\]/&body_store[self->peer_slot][0]/'
  # A body split across receives overwrites the earlier decoded bytes.
  'znet_http_server.c|method_path_headers_and_body|s/p->body_len \+= got\.body_written;/p->body_len = got.body_written;/'
  # The path includes the query string.
  'http.rs|method_path_headers_and_body|s/let Some\(path\) = parser\.path\(\) else/let Some(path) = parser.target() else/'
  # Header lookup ignores the requested name and always returns Host.
  'http.rs|method_path_headers_and_body|s/match parser\.header\(name\)/match parser.header(b"Host")/'
  # A length-declared reply is not marked streamed, so write() is refused.
  'znet_http_server.c|replies_head_and_bodyless|s/p->request_declared = declared;/p->request_declared = false;/'
  # A short transport write discards the rest of the pending head or body.
  'znet_http_server.c|replies_head_and_bodyless|s/uint32_t took = \(uint32_t\)n;/uint32_t took = p->tx_len;/'
  # Bodyless statuses accept a body.
  'reply.rs|replies_head_and_bodyless|s/if self\.bodyless\(\) && self\.body\.length\(\) != 0 \{/if false && self.bodyless() \&\& self.body.length() != 0 \{/'
  # A replied request is still treated as live for metadata calls.
  'znet_http_server.c|replies_head_and_bodyless|s/\} else if \(p->request_replied \|\| p->request_finished\) \{/} else if (p->request_finished) {/'
  # A malformed request emits REQUEST instead of Rejected.
  'http.rs|malformed_request|s/Some\(Event::Rejected \{ request, status \}\) => ZEvent \{\n            kind: 3,/Some(Event::Rejected { request, status }) => ZEvent {\n            kind: 2,/'
  # Rejected requests are not counted.
  'znet_http_server.c|malformed_request|s/stats\.rejected\+\+;/stats.rejected += 0;/'
  # Every accepted connection tries the transient class, so four peers fail.
  'znet_http_server.c|concurrency_and_transient|s/if \(server_count_durable\(server_index, s->generation\) < \(int32_t\)s->clients\) \{/if (server_count_durable(server_index, s->generation) < 0) {/'
  # The transient slot beyond the durable peers is never used.
  'znet_http_server.c|concurrency_and_transient|s/    if \(class == 0\) \{\n        opened = znx_http_open\(service_gen, 2, now, &ps, &pg\);/    if (0) {\n        opened = znx_http_open(service_gen, 2, now, \&ps, \&pg);/'
  # The TCP close callback does not retire the peer.
  'znet_http_server.c|stale_generations_and_peer_close|s/        peer_detach\(p, false\);\n    \}\n\}\n\nstatic bool tx_flush_once/        (void)p;\n    }\n}\n\nstatic bool tx_flush_once/'
  # Request.close() leaves the peer live.
  'znet_http_server.c|stale_generations_and_peer_close|s/static mp_obj_t request_close\(mp_obj_t self_in\) \{\n    http_request_t \*self = MP_OBJ_TO_PTR\(self_in\);\n    peer_t \*p = need_live\(self\);\n    peer_detach\(p, true\);/static mp_obj_t request_close(mp_obj_t self_in) {\n    http_request_t *self = MP_OBJ_TO_PTR(self_in);\n    (void)need_live(self);/'
  # Server close leaves its peers of the service open.
  'znet_http_server.c|server_close_frees_peers|s/if \(p->used && p->server_slot == \(int8_t\)self->server_slot &&/if (0 \&\& p->used \&\& p->server_slot == (int8_t)self->server_slot \&\&/'
  # Server close never queues CLOSED.
  'znet_http_server.c|design_example|s/            if \(queue_push\(&ev\)\) \{\n                servers\[index\]\.close_pending = true;\n                return;\n            \}/            if (0) {\n                servers[index].close_pending = true;\n                return;\n            }/'
  # CLOSED event carries the wrong value.
  'znet_http_server.c|server_close_frees_peers|s/make_record\(source, ZNHT_EVENT_CLOSED, mp_const_none\)/make_record(source, ZNHT_EVENT_CLOSED, mp_const_true)/'
  # clients=0 is accepted.
  'znet_http_server.c|arguments_and_lifecycle|s/if \(clients < 1 \|\| clients > 4\) \{/if (clients > 4) {/'
  # A port already in use reports EIO instead of EADDRINUSE.
  'znet_http_server.c|arguments_and_lifecycle|s/        if \(rc == ZNHT_T_BUSY\) \{\n            mp_raise_OSError\(MP_EADDRINUSE\);\n        \}/        if (rc == ZNHT_T_BUSY) {\n            mp_raise_OSError(MP_EIO);\n        }/'
  # A foreign instance may close the server.
  'znet_http_server.c|arguments_and_lifecycle|s/static mp_obj_t server_close\(mp_obj_t self_in\) \{\n    http_server_t \*self = server_ptr\(self_in\);\n    if \(!owner_ok\(self->slot, self->owner_generation\)\) \{\n        mp_raise_OSError\(MP_EBADF\);\n    \}/static mp_obj_t server_close(mp_obj_t self_in) {\n    http_server_t *self = server_ptr(self_in);/'
)

mkdir -p "$work"

rules() { # output dir, directory with the Rust sources
  rm -rf "$1"
  mkdir -p "$1/net/http" "$1/net/ffi"
  cp "$here/http_bridge.rs" "$1/http_bridge.rs"
  for f in abi admission handles schedule; do cp "$2/$f.rs" "$1/net/"; done
  for f in server_parse reply session; do cp "$2/http/$f.rs" "$1/net/http/"; done
  cp "$2/ffi/sync.rs" "$2/ffi/http.rs" "$1/net/ffi/"
  chmod -R u+w "$1"
  rustc --edition 2024 --crate-type staticlib -C panic=abort -O \
    -o "$1/libhttp.a" "$1/http_bridge.rs"
}
rules "$work/rules" "$rs"
echo "ok   bridge library from session.rs, server_parse.rs and reply.rs"

cp -R --no-preserve=mode "$mpy" "$work/mp"
cp -R "$here/unix-variant" "$work/mp/ports/unix/variants/$variant"

build() { # runtime directory, bridge library
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant \
    USER_C_MODULES="$here/usermod" ZENIBA_HTTP_LIB="$2" \
    ZENIBA_RUNTIME_DIR="$1" >> "$work/build-log" 2>&1 || { cat "$work/build-log"; return 1; }
}
exe=$work/mp/ports/unix/build-$variant/micropython
runtime_copy() { # directory
  rm -rf "$1"
  mkdir -p "$1"
  cp "$runtime"/znet_http_server.[ch] "$runtime"/modznet.[ch] "$runtime"/zeniba_ops.[ch] \
    "$runtime"/zeniba_net_ops.[ch] "$runtime"/zeniba_ipc_py.h "$runtime"/zeniba_op_open.h "$1/"
  cp "$root/firmware/net/net_abi.h" "$1/"
  chmod -R u+w "$1"
}

status=0
runtime_copy "$work/runtime"
build "$work/runtime" "$work/rules/libhttp.a"
echo "ok   unix port built"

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
  runtime_copy "$work/mutant$n"
  if [ "$file" = http.rs ] || [ "$file" = session.rs ] || [ "$file" = server_parse.rs ] || [ "$file" = reply.rs ]; then
    mkdir -p "$work/rs$n"
    cp -R "$rs"/*.rs "$rs"/http "$rs"/ffi "$work/rs$n/"
    chmod -R u+w "$work/rs$n"
    if [ "$file" = http.rs ]; then
      perl -0pi -e "$edit" "$work/rs$n/ffi/http.rs"
      if cmp -s "$rs/ffi/http.rs" "$work/rs$n/ffi/http.rs"; then echo "FAIL mutant $n did not apply"; status=1; continue; fi
    else
      perl -0pi -e "$edit" "$work/rs$n/http/$file"
      if cmp -s "$rs/http/$file" "$work/rs$n/http/$file"; then echo "FAIL mutant $n did not apply"; status=1; continue; fi
    fi
    rules "$work/rules$n" "$work/rs$n"
    lib=$work/rules$n/libhttp.a
  else
    perl -0pi -e "$edit" "$work/mutant$n/$file"
    if cmp -s "$runtime/$file" "$work/mutant$n/$file"; then echo "FAIL mutant $n did not apply"; status=1; continue; fi
  fi
  if ! build "$work/mutant$n" "$lib"; then echo "FAIL mutant $n does not build"; status=1; continue; fi
  rc=0
  run_test "$work/mutant$n.log" || rc=$?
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
