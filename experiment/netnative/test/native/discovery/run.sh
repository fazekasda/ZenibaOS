#!/usr/bin/env bash
# N76: build and run the mDNS / DNS-SD discovery binding host test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree>
#               <pinned lwIP source tree> <N07 lwipopts directory>
#               <lwip-mdns-pending.patch> <lwip-mdns-search.patch> <work directory>
#
# Needs rustc, make, perl and a C compiler on PATH. Builds the Rust library
# of the N65 to N68 HTTP server rules for the Server object, stages the pinned
# lwIP tree with the N74 pending-question and N75 search patches applied with
# --fuzz=0 and builds its core, IPv4 and mDNS objects (IGMP, responder and
# search on) with sanitizers, then builds the pinned MicroPython unix port
# (variant zeniba-netdiscovery, AddressSanitizer and UBSan) with
# znet_discovery.c, znet_http_server.c, modznet.c (ZNET_WITH_HTTP_SERVER and
# ZNET_WITH_DISCOVERY), mdns_publish.c, mdns_browse.c, zeniba_ops.c,
# zeniba_net_ops.c and the `_zdtest` harness. Runs test_discovery.py, then
# plants each mutant below in place in the ONE stable runtime directory,
# rebuilds only what changed, requires the named case to fail it, and
# restores the original file. Writes only below the work directory.
set -euo pipefail

root=$1
mpy=$2
lwip_src=$3
opts=$4
pending_patch=$5
search_patch=$6
work=$7
here=$(cd "$(dirname "$0")" && pwd)
rs=$root/firmware/src/net
runtime=$root/firmware/runtime
variant=zeniba-netdiscovery
jobs=${JOBS:-4}
RUN_TIMEOUT_S=${RUN_TIMEOUT_S:-300}
cc=${CC:-cc}

# Each mutant: the file, the case that must catch it, then a perl substitution
# on the stable runtime copy. Every mutant must apply.
mutants=(
  # A second advertisement on the interface is accepted (capacity check gone).
  'znet_discovery.c|capacity_refusals|s/    if \(r->used\) \{\n        bool same_owner = r->owner_slot == slot && r->owner_generation == generation;\n        unlock_state\(s\);\n        mp_raise_OSError\(same_owner \? MP_EBUSY : MP_ENOMEM\);\n    \}/    if (0) {\n        (void)slot;\n        (void)generation;\n    }/'
  # Another owner's service slot refusal reports EIO instead of ENOMEM.
  'znet_discovery.c|capacity_refusals|s/mp_raise_OSError\(same_owner \? MP_EBUSY : MP_ENOMEM\);/mp_raise_OSError(same_owner ? MP_EBUSY : MP_EIO);/'
  # The browse table holds only one entry (second slot refused).
  'znet_discovery.c|browse_capacity|s/    if \(index == ZND_BROWSE_MAX\) \{/    if (index >= ZND_BROWSE_MAX - 1u) {/'
  # A duplicate browse for the same owner is not refused.
  'znet_discovery.c|browse_capacity|s/        if \(browses\[i\]\.used && browses\[i\]\.owner_slot == slot &&\n            browses\[i\]\.owner_generation == generation\) \{\n            unlock_state\(s\);\n            mp_raise_OSError\(MP_EBUSY\);\n        \}/        if (0) {\n            (void)i;\n        }/'
  # Server ownership is ignored, so another instance may advertise.
  'znet_discovery.c|foreign_owner|s/    if \(!ref\.owned \|\| !ref\.open \|\| !ref\.listener_open\) \{/    if (!ref.open || !ref.listener_open) {/'
  # Server ownership is ignored by withdraw().
  'znet_discovery.c|foreign_owner|s/    if \(!ref\.owned\) \{\n        unlock_state\(s\);\n        mp_raise_OSError\(MP_EBADF\);\n    \}\n    advert_rec_t \*r = &adverts\[0\];/    advert_rec_t *r = \&adverts[0];/'
  # A closed server still advertises: its checks are skipped and a missing
  # listener record is treated as a live one.
  'znet_discovery.c|closed_server|s/    if \(!ref\.owned \|\| !ref\.open \|\| !ref\.listener_open\) \{/    if (!ref.owned) {/; s/            if \(!znd_port->listener_info\(znd_ctx, w\.listener, &linfo\) \|\| n == NULL \|\|\n                ip4_addr_isany_val\(\*netif_ip4_addr\(n\)\) \|\|\n                linfo\.state != ZN_TCP_LISTEN_OPEN \|\| linfo\.port != w\.port \|\|\n                linfo\.address != ip4_addr_get_u32\(netif_ip4_addr\(n\)\)\) \{\n                w\.status = ZN_STATUS_STALE;\n            \} else \{/            if (n == NULL) {\n                w.status = ZN_STATUS_CLOSED;\n            } else {\n                if (!znd_port->listener_info(znd_ctx, w.listener, \&linfo) ||\n                    linfo.state != ZN_TCP_LISTEN_OPEN || linfo.port != w.port ||\n                    linfo.address != ip4_addr_get_u32(netif_ip4_addr(n))) {\n                    memset(\&linfo, 0, sizeof(linfo));\n                    linfo.state = ZN_TCP_LISTEN_OPEN;\n                    linfo.port = w.port;\n                    linfo.address = ip4_addr_get_u32(netif_ip4_addr(n));\n                }/'
  # A failed core 0 advertise is reported with status 0 (no exception).
  'znet_discovery.c|no_live_listener|s/            \} else if \(r->sync_waiter\) \{\n                r->sync_status = w->status;\n                r->failed_wait = 1;\n                r->sync_waiter = 0;\n            \} else \{/            } else if (r->sync_waiter) {\n                r->sync_status = 0;\n                r->failed_wait = 1;\n                r->sync_waiter = 0;\n            } else {/'
  # znd_step runs off core 0 (guard removed).
  'znet_discovery.c|worker_and_core0|s/    if \(!znd_bound \|\| znd_port == NULL \|\| !on_core0\(\)\) \{\n        return;\n    \}\n    uint32_t s0 = lock_state\(\);/    if (!znd_bound || znd_port == NULL) {\n        return;\n    }\n    uint32_t s0 = lock_state();/'
  # A rename collision is not surfaced as a RENAMED event.
  'znet_discovery.c|collision_rename_surfaced|s/                    disc_event_t ev = make_event\(ZND_EVENT_RENAMED, 1, slot, ogen, 0\);\n                    set_event_name\(&ev, r->shown\);\n                    if \(queue_push_data_locked\(slot, &ev, source\)\) \{\n                        wake_owner = true;\n                    \}/                    disc_event_t ev = make_event(ZND_EVENT_RENAMED, 1, slot, ogen, 0);\n                    set_event_name(\&ev, r->shown);\n                    (void)ev;/'
  # Probing success is not surfaced as an ADVERTISED event.
  'znet_discovery.c|advertise_example|s/                        disc_event_t ev = make_event\(ZND_EVENT_ADVERTISED, 1, slot, ogen, 0\);\n                        set_event_name\(&ev, r->shown\);\n                        if \(queue_push_data_locked\(slot, &ev, source\)\) \{\n                            wake_owner = true;\n                        \}/                        disc_event_t ev = make_event(ZND_EVENT_ADVERTISED, 1, slot, ogen, 0);\n                        set_event_name(\&ev, r->shown);\n                        (void)ev;/'
  # An interface epoch change no longer withdraws the advertisement.
  'znet_discovery.c|epoch_change_withdraws|s/        \(void\)zn_mdns_interface\(&znd_mdns, epoch\);/        (void)epoch;/'
  # An interface epoch change no longer invalidates a browse.
  'znet_discovery.c|browse_invalidation|s/        \(void\)zn_mdns_browse_interface\(&znd_browser, epoch\);/        (void)epoch;/'
  # A vanished listener no longer withdraws the advertisement on poll.
  'znet_discovery.c|listener_lost_withdraws|s/            if \(!znd_port->listener_info\(znd_ctx, w\.listener, &linfo\) \|\|\n                linfo\.state != ZN_TCP_LISTEN_OPEN \|\| linfo\.port != w\.port \|\|\n                linfo\.address != ip4_addr_get_u32\(netif_ip4_addr\(n\)\)\) \{/            if (0) {/'
  # Server close does not mark the advertisement withdrawn.
  'znet_http_server.c|server_close_withdraws|s/    znd_server_closed_locked\(self->server_slot, self->generation\);/    (void)0;/'
  # Owner stop does not retire the owner's browse.
  'znet_discovery.c|owner_stop_withdraws|s/        if \(r->used && r->owner_slot == slot && r->owner_generation == generation\) \{\n            if \(r->obj != MP_OBJ_NULL\) \{\n                browse_obj_t \*obj = browse_obj_of\(r->obj\);\n                obj->open = 0;\n                obj->closed = 1;\n            \}\n            r->end_pending = 1;/        if (0) {\n            if (r->obj != MP_OBJ_NULL) {\n                browse_obj_t *obj = browse_obj_of(r->obj);\n                obj->open = 0;\n                obj->closed = 1;\n            }\n            r->end_pending = 1;/'
  # A VM reset no longer releases the live advertisement.
  'znet_discovery.c|reset_withdraws|s/    if \(adverts\[0\]\.started\) \{\n        \(void\)zn_mdns_release\(&znd_mdns, &adverts\[0\]\.id\);\n    \}/    if (0) {\n        (void)adverts;\n    }/'
  # Browse close does not request the cancel.
  'znet_discovery.c|browse_close_cancels|s/    if \(r != NULL\) \{\n        r->end_pending = 1;\n        r->end_silent = 0;\n        r->end_invalidated = 0;\n        r->start_pending = 0;\n        step_hint = true;\n    \}\n    unlock_state\(s\);\n    if \(on_core0\(\)\) \{/    if (r != NULL) {\n        r->start_pending = 0;\n    }\n    unlock_state(s);\n    if (on_core0()) {/'
  # A worker close requested before drop+gc loses the promised CLOSED.
  'znet_discovery.c|browse_close_worker_gc|s/    if \(r != NULL \&\& self->browse_slot < ZND_BROWSE_MAX\) \{\n        MP_STATE_VM\(znd_browse_sources\)\[self->browse_slot\] = MP_OBJ_FROM_PTR\(self\);\n    \}\n//; s/    unlock_state\(s\);\n    return mp_const_none;\n\}\n\nstatic mp_obj_t browse_enter/    if (r != NULL \&\& r->obj == self_in) {\n        r->obj = MP_OBJ_NULL;\n    }\n    unlock_state(s);\n    return mp_const_none;\n}\n\nstatic mp_obj_t browse_enter/'
  # A discovery MemoryError leaves already appended HTTP events un-requeued.
  'modznet.c|http_and_discovery_requeue_on_raise|s/        znht_append_events_rollback\(slot, generation\);/        (void)slot;/'
  # The browse mirror is never updated from the snapshot.
  'znet_discovery.c|browse_basics|s/    r->snap = \*ns;/    (void)ns;/'
  # A visible change is never detected (result_equal always true).
  'znet_discovery.c|browse_updates_and_expiry|s/static int result_equal\(const zn_mdns_browse_result_t \*a, const zn_mdns_browse_result_t \*b\) \{/static int result_equal(const zn_mdns_browse_result_t *a, const zn_mdns_browse_result_t *b) {\n    (void)a;\n    (void)b;\n    return 1;/'
  # A removed entry is not reported (its reservation is released silently).
  'znet_discovery.c|browse_updates_and_expiry|s/        if \(source != MP_OBJ_NULL\) \{\n            disc_event_t ev = make_event\(ZND_EVENT_BROWSE_REMOVED, 1, slot, ogen, 0\);\n            set_event_name\(&ev, old->entries\[i\]\.instance\);\n            queue_push_ending_locked\(slot, &ev, source\);\n            wake_owner = true;\n        \} else \{\n            queue_unreserve_locked\(slot, 1\);\n        \}/        queue_unreserve_locked(slot, 1);/'
  # An ending event is dropped when the queue is full of data events.
  'znet_discovery.c|queue_full_ending|s/static void queue_push_ending_locked\(uint8_t slot, const disc_event_t \*ev, mp_obj_t source\) \{\n    queue_unreserve_locked\(slot, 1\);\n    queue_append_locked\(slot, ev, source\);\n\}/static void queue_push_ending_locked(uint8_t slot, const disc_event_t *ev, mp_obj_t source) {\n    if (queue_need_locked(slot) >= ZND_EVENTS_MAX) {\n        stats.data_dropped++;\n        queue_unreserve_locked(slot, 1);\n        return;\n    }\n    queue_unreserve_locked(slot, 1);\n    queue_append_locked(slot, ev, source);\n}/'
  # A failed batch build requeues only the events after the first.
  'znet_discovery.c|events_requeue_on_raise|s/            for \(uint32_t k = done_n; k > 0; k--\) \{\n                \(void\)queue_requeue_front_locked\(slot, &done\[k - 1\]\.ev, done\[k - 1\]\.source\);\n                stats\.requeued\+\+;\n            \}/            for (uint32_t k = done_n; k > 1; k--) {\n                (void)queue_requeue_front_locked(slot, \&done[k - 1].ev, done[k - 1].source);\n                stats.requeued++;\n            }/'
  # The re-signal when a full batch leaves events queued is skipped.
  'znet_discovery.c|design_example_watch|s/    if \(max == 0\) \{\n        uint32_t s = lock_state\(\);\n        bool pending = queue_has_locked\(slot, generation\);\n        unlock_state\(s\);\n        if \(pending\) \{\n            signal_owner\(slot, generation\);\n        \}\n        return;\n    \}/    if (max == 0) {\n        return;\n    }/'
  # An invalidated browse is reported as a plain CLOSED event.
  'znet_discovery.c|browse_invalidation|s/        disc_event_t ev = make_event\(invalidated \? ZND_EVENT_BROWSE_INVALIDATED : ZNHT_EVENT_CLOSED,/        disc_event_t ev = make_event(ZNHT_EVENT_CLOSED,/'
)

mkdir -p "$work"

# The Rust library of the HTTP server rules (the Server object lives in
# znet_http_server.c and needs the real FFI symbols to link).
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

# Stage the pinned lwIP tree with both staged mDNS patches (--fuzz=0).
rm -rf "$work/lwip"
cp -R --no-preserve=mode "$lwip_src" "$work/lwip"
chmod -R u+w "$work/lwip"
patch -s -p1 --fuzz=0 --no-backup-if-mismatch -d "$work/lwip" < "$pending_patch"
patch -s -p1 --fuzz=0 --no-backup-if-mismatch -d "$work/lwip" < "$search_patch"
grep -q '^mdns_resp_cancel_pending_questions(struct netif \*netif)$' \
  "$work/lwip/src/apps/mdns/mdns.c"
grep -q '^mdns_search_host(const char \*name' "$work/lwip/src/apps/mdns/mdns.c"
echo "ok   lwIP staged with the pending and search patches"

# The lwIP core with IGMP, the mDNS responder and search, under sanitizers.
san=(-O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined -fno-sanitize-recover=all)
lwip_flags=(-std=gnu11 -w "${san[@]}" -I "$here/include" -I "$opts" -I "$work/lwip/src/include")
mkdir -p "$work/lwip-obj"
mapfile -t lwip_srcs < <(find "$work/lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                         find "$work/lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort;
                         find "$work/lwip/src/apps/mdns" -maxdepth 1 -name '*.c' | sort)
test "${#lwip_srcs[@]}" -gt 18
i=0
for src in "${lwip_srcs[@]}"; do
  "$cc" "${lwip_flags[@]}" -c "$src" -o "$work/lwip-obj/$(basename "$src" .c).o" &
  i=$((i + 1))
  if [ $((i % jobs)) -eq 0 ]; then wait; fi
done
wait
for src in "${lwip_srcs[@]}"; do
  obj="$work/lwip-obj/$(basename "$src" .c).o"
  test -s "$obj" || "$cc" "${lwip_flags[@]}" -c "$src" -o "$obj"
done
ar rcs "$work/liblwip.a" "$work/lwip-obj"/*.o
echo "ok   lwIP library built (${#lwip_srcs[@]} files)"

if [ ! -d "$work/mp" ]; then
  cp -R --no-preserve=mode "$mpy" "$work/mp"
fi
mkdir -p "$work/mp/ports/unix/variants/$variant"
cp -R "$here/unix-variant/." "$work/mp/ports/unix/variants/$variant/"

# The stable runtime directory: every mutant is planted, built and restored
# here in place, so only the mutated file recompiles.
runtime_copy() { # directory
  rm -rf "$1"
  mkdir -p "$1"
  cp "$runtime"/znet_discovery.[ch] "$runtime"/znet_http_server.[ch] \
    "$runtime"/znet_ws.[ch] "$runtime"/znet_portal.[ch] \
    "$runtime"/modznet.[ch] "$runtime"/zeniba_ops.[ch] \
    "$runtime"/zeniba_net_ops.[ch] "$runtime"/zeniba_ipc_py.h "$runtime"/zeniba_op_open.h "$1/"
  cp "$root/firmware/net/net_abi.h" "$1/"
  chmod -R u+w "$1"
}
build() { # runtime directory, bridge library
  # Delete qstr.i.last so make preprocesses all sources; the incremental
  # one-source path trips makeqstrdefs.py when a header comes first.
  rm -f "$work/mp/ports/unix/build-$variant/genhdr/qstr.i.last"
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant \
    USER_C_MODULES="$here/usermod" ZENIBA_HTTP_LIB="$2" \
    ZENIBA_RUNTIME_DIR="$1" ZD_LWIP_DIR="$work/lwip" ZD_LWIP_LIB="$work/liblwip.a" \
    >> "$work/build-log" 2>&1 || { cat "$work/build-log"; return 1; }
}
exe=$work/mp/ports/unix/build-$variant/micropython

status=0
runtime_copy "$work/runtime"
build "$work/runtime" "$work/rules/libhttp.a"
echo "ok   unix port built"

# The znet module compiles with the discovery flag and its prerequisite.
if ! "$cc" -fsyntax-only -std=gnu11 -DZNET_WITH_HTTP_SERVER -DZNET_WITH_DISCOVERY \
  -I"$work/mp" -I"$work/mp/ports/unix" -I"$work/mp/ports/unix/variants/$variant" \
  -I"$work/mp/py" -I"$work/mp/extmod" -I"$work/mp/shared" \
  -I"$work/mp/ports/unix/build-$variant" -I"$work/runtime" -I"$root/firmware/net" \
  -I"$work/lwip/src/include" -I"$here/include" -I"$opts" \
  "$work/runtime/modznet.c" > "$work/dual-compile.log" 2>&1; then
  cat "$work/dual-compile.log"
  echo "FAIL modznet.c compile with ZNET_WITH_DISCOVERY"
  exit 1
fi
echo "ok   modznet.c compiles with ZNET_WITH_DISCOVERY"

# The znet module and HTTP server compile with every HTTP server feature on.
for src in modznet.c znet_http_server.c; do
  if ! "$cc" -fsyntax-only -std=gnu11 -DZNET_WITH_HTTP_SERVER -DZNET_WITH_DISCOVERY \
    -DZNET_WITH_WS -DZNET_WITH_PORTAL \
    -I"$work/mp" -I"$work/mp/ports/unix" -I"$work/mp/ports/unix/variants/$variant" \
    -I"$work/mp/py" -I"$work/mp/extmod" -I"$work/mp/shared" \
    -I"$work/mp/ports/unix/build-$variant" -I"$work/runtime" -I"$root/firmware/net" \
    -I"$work/lwip/src/include" -I"$here/include" -I"$opts" \
    "$work/runtime/$src" > "$work/all-flags-compile.log" 2>&1; then
    cat "$work/all-flags-compile.log"
    echo "FAIL $src compile with all HTTP server feature flags"
    exit 1
  fi
done
echo "ok   modznet.c and znet_http_server.c compile with all feature flags"

run_test() { # output file
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 "$RUN_TIMEOUT_S" "$exe" "$here/test_discovery.py" > "$1" 2>&1
}
rc=0
run_test "$work/test-log" || rc=$?
cat "$work/test-log"
if [ "$rc" -ne 0 ]; then
  echo "FAIL test run (exit $rc)"
  exit 1
fi
echo "ok   test run (status 0)"

if [ -n "${NO_MUTANTS:-}" ]; then
  if [ "$status" -eq 0 ]; then
    echo "discovery host tests: ok"
  fi
  exit "$status"
fi

# Pristine copies so every mutant starts from the original and a failed build
# is always restored.
mkdir -p "$work/pristine"
cp -f "$runtime"/znet_discovery.c "$runtime"/znet_http_server.c "$runtime"/modznet.c "$work/pristine/"

n=0
for entry in "${mutants[@]}"; do
  n=$((n+1))
  IFS='|' read -r file expect edit <<< "$entry"
  cp -f "$work/pristine/$file" "$work/runtime/$file"
  perl -0pi -e "$edit" "$work/runtime/$file"
  if cmp -s "$work/pristine/$file" "$work/runtime/$file"; then
    cp -f "$work/pristine/$file" "$work/runtime/$file"
    echo "FAIL mutant $n did not apply"
    status=1
    continue
  fi
  if ! build "$work/runtime" "$work/rules/libhttp.a"; then
    cp -f "$work/pristine/$file" "$work/runtime/$file"
    echo "FAIL mutant $n does not build"
    status=1
    continue
  fi
  rc=0
  run_test "$work/mutant$n.log" || rc=$?
  cp -f "$work/pristine/$file" "$work/runtime/$file"
  if [ "$rc" -eq 0 ]; then
    cat "$work/mutant$n.log"
    echo "FAIL mutant $n was not caught"
    status=1
  elif grep -q "^FAIL case_$expect:" "$work/mutant$n.log"; then
    echo "ok   mutant $n caught by: $expect"
  elif grep -q "runtime error\|AddressSanitizer\|lwIP assertion\|FAIL lwIP core" "$work/mutant$n.log"; then
    echo "ok   mutant $n stopped by a sanitizer or lwIP assertion in or after: $expect"
  else
    grep -A3 '^FAIL' "$work/mutant$n.log" || tail -n 20 "$work/mutant$n.log"
    echo "FAIL mutant $n failed elsewhere (exit $rc)"
    status=1
  fi
done

# Every runtime file must be back to the pristine source.
for f in znet_discovery.c znet_http_server.c modznet.c; do
  cmp -s "$work/pristine/$f" "$work/runtime/$f" || { echo "FAIL runtime $f differs from the original"; status=1; }
done

if [ "$status" -eq 0 ]; then
  echo "discovery host tests: ok"
fi
exit "$status"
