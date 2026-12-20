#!/usr/bin/env bash
# N78: build and run the portal binding host test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree> <work directory> [lwip tree] [n50 patch] [dhcp fixture]
#
# Needs rustc, make, perl and a C compiler on PATH. Builds one static library
# from portal_bridge.rs and the unchanged N65 parser, N66 reply writer, N67
# session scheduler, ffi/http_server.rs, portal.rs and ffi/portal.rs, builds
# the pinned MicroPython unix port (variant zeniba-netportal, AddressSanitizer
# and UBSan) with znet_http_server.c, znet_portal.c, modznet.c
# (ZNET_WITH_HTTP_SERVER, ZNET_WITH_PORTAL), zeniba_ops.c, zeniba_net_ops.c
# and the _zptest runtime/transport/service model, runs test_portal.py, then
# plants each mutant below into a copy of the named source, rebuilds only what
# changed and requires the named case to fail it. Writes only below the work
# directory.
set -euo pipefail

root=$1
mpy=$2
work=$3
lwip=${4:-}
patchfile=${5:-}
dhcp_fix=${6:-}
here=$(cd "$(dirname "$0")" && pwd)
rs=$root/firmware/src/net
runtime=$root/firmware/runtime
variant=zeniba-netportal
jobs=${JOBS:-4}
RUN_TIMEOUT_S=${RUN_TIMEOUT_S:-300}
cc=${CC:-cc}

# Each mutant: the file, the case that must catch it, then a perl substitution
# on the copy. Every mutant must apply.
mutants=(
  # Failed enable does not roll back the completed steps.
  'znet_portal.c|enable_and_rollback|s/        release_steps\(undo\);/        (void)undo;/'
  # The rollback plan is ignored, so a failed DNS open leaks port 80.
  'znet_portal.c|enable_and_rollback|s/        znp_steps_t undo = znx_portal_rollback\(done, failed_step\);/        znp_steps_t undo = ZNP_STEP_NONE;\n        (void)failed_step;/'
  # The error code is passed as the failed step mask; only IO happens to
  # leave all completed bits set, so BUSY/INVALID leak port 80.
  'znet_portal.c|rollback_every_step|s/znx_portal_rollback\(done, failed_step\);/znx_portal_rollback(done, (znp_steps_t){(uint32_t)failure});\n        (void)failed_step;/'
  # DNS open receives the captured epoch instead of the live current epoch.
  'znet_portal.c|epoch_change_before_dns_open|s/current\.interface_epoch, ap\.address/ap.interface_epoch, ap.address/'
  # The server finaliser drops its own portal teardown step.
  'znet_http_server.c|finaliser_teardown|s/    server_close_locked\(self, false, NULL\);\n    unlock_state\(s\);\n#ifdef ZNET_WITH_PORTAL\n    znpt_step\(\);\n#endif/    server_close_locked(self, false, NULL);\n    unlock_state(s);/'
  # The portal acquires TLS port 443 instead of plain HTTP port 80.
  'znet_portal.c|enable_and_rollback|s/    int port_rc = svc->port_acquire\(svc_ctx, 80\);/    int port_rc = svc->port_acquire(svc_ctx, 443);/'
  # A conflicting port 80 is ignored and the transaction continues.
  'znet_portal.c|enable_and_rollback|s/    if \(port_rc != 0\) \{\n        failure = ZNP_E_CONFLICT;/    if (port_rc == 12345) \{\n        failure = ZNP_E_CONFLICT;/'
  # The AP-active check is skipped, so enable tries DNS without a claim.
  'znet_portal.c|enable_and_rollback|s/    int32_t check = znx_portal_check_enable\(port, 1, 1, ap\.active \? 1u : 0u, path,\n                                            \(uint32_t\)path_len\);/    int32_t check = znx_portal_check_enable(port, 1, 1, 1u, path,\n                                            (uint32_t)path_len);/'
  # A failed enable does not release DHCP DNS (disable path leaves it on).
  'znet_portal.c|enable_and_rollback|s/    if \(znp_steps_has\(steps, ZNP_STEP_DHCP\)\) \{/    if (false \&\& znp_steps_has(steps, ZNP_STEP_DHCP)) {/'
  # A failed enable does not close DNS, leaving UDP 53 open.
  'znet_portal.c|enable_and_rollback|s/    if \(znp_steps_has\(steps, ZNP_STEP_DNS\)\) \{/    if (false \&\& znp_steps_has(steps, ZNP_STEP_DNS)) {/'
  # Port 80 is not released after a failed enable.
  'znet_portal.c|enable_and_rollback|s/    if \(znp_steps_has\(steps, ZNP_STEP_PORT80\)\) \{/    if (false \&\& znp_steps_has(steps, ZNP_STEP_PORT80)) {/'
  # Every enable reuses identity sequence 1 instead of a fresh one.
  'znet_portal.c|enable_and_rollback|s/    identity\.sequence = new_sequence\(\);/    identity.sequence = new_sequence() * 0u + 1u;/'
  # The caller ownership check is skipped.
  'znet_portal.c|arguments_and_ownership|s/    if \(!znht_server_query_locked\(self, &info, &owned\) \|\| !owned \|\| !info\.open\) \{/    if (!znht_server_query_locked(self, \&info, \&owned) || !info.open) {/'
  # Server close does not request portal teardown.
  'znet_portal.c|teardown_on_each_trigger|s/    if \(P\.active && P\.server_slot == server_slot && P\.server_generation == server_generation\) \{\n        \(void\)pending_teardown_locked\(ZNP_TRIGGER_SERVER_CLOSE\);\n    \}/    (void)server_slot;\n    (void)server_generation;/'
  # Owner stop does not request portal teardown.
  'znet_portal.c|teardown_on_each_trigger|s/    if \(P\.active && P\.owner_slot == slot && P\.owner_generation == generation\) \{\n        touched = pending_teardown_locked\(ZNP_TRIGGER_OWNER_STOP\);\n    \}/    if (false \&\& P.active \&\& P.owner_slot == slot \&\& P.owner_generation == generation) {\n        touched = pending_teardown_locked(ZNP_TRIGGER_OWNER_STOP);\n    }/'
  # A link change away from the hotspot does not tear down the portal.
  'znet_portal.c|teardown_on_each_trigger|s/        doomed = znx_portal_should_teardown\(ZNP_TRIGGER_LINK_CHANGE, snapshot->mode,\n                                             snapshot->phase, snapshot->interface_epoch,\n                                             P\.portal_epoch\) != 0;/        doomed = false;/'
  # Probe path classification is removed; a local-Host probe reaches the app.
  'portal.rs|probes_fixed_local_url|s/    if probe_method\(method\) && is_probe_path\(path\) \{/    if false \&\& probe_method(method) \&\& is_probe_path(path) {/'
  # Foreign Host requests pass to the app instead of redirecting.
  'portal.rs|probes_fixed_local_url|s/    if !host_is_local\(host\) \{/    if false \&\& !host_is_local(host) {/'
  # The server port must be 80; removing the check allows other ports.
  'portal.rs|enable_and_rollback|s/    if port != HTTP_PORT \{/    if false \&\& port != HTTP_PORT {/'
  'ffi/portal.rs|probes_fixed_local_url|s/        match portal::fixed_location\(p\.path\(\), out\) \{/        match portal::fixed_location(host, out) {/'
  # The Head-with-body path skips the portal decision, so a body-bearing
  # foreign-Host request reaches the app.
  'znet_http_server.c|probes_fixed_local_url|s/            if \(redir > 0\) \{/            if (false \&\& redir > 0) {/'
  # znpt_step() ignores the core 0 guard, so a slot-1/core-1 app runs the
  # enable service callbacks on core 1 instead of deferring to core 0.
  'znet_portal.c|worker_portal_on_core0|s/    if \(!zi_port_core0\(\)\) \{\n        return;\n    \}/    (void)0;/'
  # Closing the server does not cancel pending portal requests, so a queued
  # enable still runs and leaks service state after the close.
  'znet_portal.c|pending_then_close|s/    cancel_pending_for_server_locked\(server_slot, server_generation, ZNP_E_CLOSED\);/    if (server_slot == 255u) cancel_pending_for_server_locked(server_slot, server_generation, ZNP_E_CLOSED);/'
  # PortalOp ownership ignores the owner generation, so an old result is
  # delivered to a new owner that reused the slot.
  'znet_portal.c|stale_portal_result|s/    return !current_instance\(&slot, &generation\) \|\|\n           \(slot == op->owner_slot && generation == op->owner_generation\);/    return !current_instance(\&slot, \&generation) || (slot == op->owner_slot);/'
  # PortalOp.__del__ no longer releases its request record, leaking pending
  # and completed slots when an op is dropped without observing it.
  'znet_portal.c|op_finaliser_pending|s/    release_op\(MP_OBJ_TO_PTR\(self_in\)\);\n    return mp_const_none;/    (void)self_in;\n    return mp_const_none;/'
  # run_enable() does not revalidate the owning server entry before touching
  # the service, so a request published across an owner stop still enables.
  'znet_portal.c|publication_race_revalidation|s/    if \(!znht_server_live_locked\(server_slot, server_generation, owner_slot, owner_generation\)\) \{/    if (false \&\& !znht_server_live_locked(server_slot, server_generation, owner_slot, owner_generation)) {/'
)

mkdir -p "$work"

rules() { # output dir, directory with the Rust sources
  rm -rf "$1"
  mkdir -p "$1/net/http" "$1/net/ffi"
  cp "$here/portal_bridge.rs" "$1/portal_bridge.rs"
  for f in abi admission handles schedule portal; do cp "$2/$f.rs" "$1/net/"; done
  for f in server_parse reply session; do cp "$2/http/$f.rs" "$1/net/http/"; done
  cp "$2/ffi/sync.rs" "$2/ffi/http_server.rs" "$2/ffi/portal.rs" "$1/net/ffi/"
  chmod -R u+w "$1"
  rustc --edition 2024 --crate-type staticlib -C panic=abort -O \
    -o "$1/libportal.a" "$1/portal_bridge.rs"
}
rules "$work/rules" "$rs"
echo "ok   bridge library from portal.rs, ffi/portal.rs and the HTTP server rules"

mkdir -p "$work"
if [ ! -d "$work/mp/ports/unix" ]; then
  cp -R --no-preserve=mode "$mpy" "$work/mp"
fi
rm -rf "$work/mp/ports/unix/variants/$variant"
cp -R "$here/unix-variant" "$work/mp/ports/unix/variants/$variant"

build() { # runtime directory, bridge library
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant \
    USER_C_MODULES="$here/usermod" ZENIBA_PORTAL_LIB="$2" \
    ZENIBA_RUNTIME_DIR="$1" >> "$work/build-log" 2>&1 || { cat "$work/build-log"; return 1; }
}
exe=$work/mp/ports/unix/build-$variant/micropython
runtime_copy() { # directory; copies over the stable copy, never removes it
  local dir=$1
  mkdir -p "$dir"
  cp "$runtime"/znet_http_server.[ch] "$runtime"/znet_portal.[ch] "$runtime"/modznet.[ch] \
    "$runtime"/zeniba_ops.[ch] "$runtime"/zeniba_net_ops.[ch] "$runtime"/zeniba_ipc_py.h \
    "$runtime"/zeniba_op_open.h "$root/firmware/net/net_abi.h" "$dir/"
  chmod u+w "$dir"/*
}

status=0
runtime_copy "$work/runtime"
build "$work/runtime" "$work/rules/libportal.a"
echo "ok   unix port built"

run_test() { # output file
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 600 "$exe" "$here/test_portal.py" > "$1" 2>&1
}
rc=0
run_test "$work/test-log" || rc=$?
cat "$work/test-log"
if [ "$rc" -ne 0 ]; then echo "FAIL test run (exit $rc)"; exit 1; fi
echo "ok   test run (status 0)"

if [ -z "${NO_MUTANTS:-}" ]; then
n=0
for entry in "${mutants[@]}"; do
  n=$((n+1))
  IFS='|' read -r file expect edit <<< "$entry"
  lib=$work/rules/libportal.a
  restore_file=""
  if [ "$file" = portal.rs ] || [ "$file" = ffi/portal.rs ]; then
    mkdir -p "$work/rs$n"
    cp -R "$rs"/*.rs "$rs"/http "$rs"/ffi "$work/rs$n/"
    chmod -R u+w "$work/rs$n"
    perl -0pi -e "$edit" "$work/rs$n/$file"
    if cmp -s "$rs/$file" "$work/rs$n/$file"; then echo "FAIL mutant $n did not apply"; status=1; continue; fi
    rules "$work/rules$n" "$work/rs$n"
    lib=$work/rules$n/libportal.a
  else
    restore_file=$file
    perl -0pi -e "$edit" "$work/runtime/$file"
    if cmp -s "$runtime/$file" "$work/runtime/$file"; then
      cp "$runtime/$file" "$work/runtime/$file"
      echo "FAIL mutant $n did not apply"; status=1; continue
    fi
  fi
  rm -f "$exe"
  rc=0
  if ! build "$work/runtime" "$lib"; then
    echo "FAIL mutant $n does not build"
    rc=99
  else
    rc=0
    run_test "$work/mutant$n.log" || rc=$?
  fi
  if [ -n "$restore_file" ]; then
    cp "$runtime/$restore_file" "$work/runtime/$restore_file"
    touch "$work/runtime/$restore_file"
  fi
  if [ "$rc" -eq 99 ]; then
    status=1
  elif [ "$rc" -eq 0 ]; then
    echo "FAIL mutant $n was not caught"; status=1
  elif grep -q "^FAIL $expect\$" "$work/mutant$n.log"; then
    echo "ok   mutant $n caught by: $expect"
  else
    grep -A3 '^FAIL' "$work/mutant$n.log" || tail -n 20 "$work/mutant$n.log"
    echo "FAIL mutant $n failed elsewhere (exit $rc)"; status=1
  fi
done
fi

# Native real-lwIP part: portal_dns.c + N27 UDP + the N50 patched DHCP server
# over the pinned lwIP core and the N50 wire fixture.
if [ -n "$lwip" ] && [ -n "$patchfile" ] && [ -d "$dhcp_fix" ]; then
  net=$root/firmware/net
  ndir="$work/portal_net"
  rm -rf "$ndir"
  mkdir -p "$ndir/patched/shared/netutils"
  cp "$mpy/shared/netutils/dhcpserver.c" "$mpy/shared/netutils/dhcpserver.h" \
    "$ndir/patched/shared/netutils/"
  chmod u+w "$ndir/patched/shared/netutils/"*
  if (cd "$ndir/patched" && patch -s -p1 --no-backup-if-mismatch < "$patchfile"); then
    echo "ok   native N50 patch applies"
  else
    echo "FAIL native N50 patch"; exit 1
  fi
  mapfile -t lsrcs < <(find "$lwip/src/core" -maxdepth 1 -name '*.c' | sort;
                       find "$lwip/src/core/ipv4" -maxdepth 1 -name '*.c' | sort)
  test "${#lsrcs[@]}" -gt 15
  ndhcp=$dhcp_fix
  netflags=(-U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=0 -include stdbool.h -DMICROPY_PY_LWIP=1 \
            "-DDHCPS_TICKS_MS64()=harness_ticks_ms64()")
  build_net() { # name flags...
    local name=$1; shift
    "$cc" -std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter -Wno-address \
      -Wno-format-truncation -I "$ndhcp/include" -I "$ndhcp" -I "$ndir/patched" \
      -I "$net" -I "$lwip/src/include" "${netflags[@]}" "$@" \
      -c -o "$ndir/server-$name.o" "$ndir/patched/shared/netutils/dhcpserver.c"
    "$cc" -std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter -Wno-address \
      -Wno-format-truncation -I "$ndhcp/include" -I "$ndhcp" -I "$ndir/patched" \
      -I "$net" -I "$lwip/src/include" "$@" \
      -o "$ndir/$name" "$here/test_portal_net.c" "$net/portal_dns.c" "$net/udp.c" \
      "$ndhcp/wire.c" "$ndir/server-$name.o" "${lsrcs[@]}"
  }
  if build_net sanitized -O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined \
       -fno-sanitize-recover=all; then
    if ASAN_OPTIONS=detect_leaks=1 timeout -k 5 "$RUN_TIMEOUT_S" "$ndir/sanitized" \
         > "$ndir/sanitized.log" 2>&1; then
      cat "$ndir/sanitized.log"
      echo "ok   native portal net build sanitized (status 0)"
    else
      cat "$ndir/sanitized.log"; echo "FAIL native portal net sanitized"; status=1
    fi
  else
    echo "FAIL native portal net sanitized build"; status=1
  fi
  if build_net plain -O2; then
    if timeout -k 5 "$RUN_TIMEOUT_S" "$ndir/plain" > "$ndir/plain.log" 2>&1; then
      echo "ok   native portal net build plain (status 0)"
    else
      cat "$ndir/plain.log"; echo "FAIL native portal net plain"; status=1
    fi
  else
    echo "FAIL native portal net plain build"; status=1
  fi
fi

if [ "$status" -eq 0 ]; then
  echo "portal host tests: ok"
fi
exit "$status"
