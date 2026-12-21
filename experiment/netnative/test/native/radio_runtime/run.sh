#!/usr/bin/env bash
# N88: the runtime binding of the zrb_* seams (firmware/runtime/znet_radio_runtime.c)
# and the core 0 dispatch of the radio service (firmware/runtime/znet_radio_dispatch.c).
# The runtime runs with pico-sdk, CYW43, lwIP DHCP and FFI stubs (stub/); the
# dispatch runs with a real core 1 thread against the fake adapter table in
# dispatch_test.c. Each scenario runs in its own process. Then each mutant below
# is planted in a copy of the source and must make at least one scenario fail.
#
# usage: run.sh <repository root> <work directory>
#
# Needs a C compiler (CC, default gcc) and POSIX threads. Writes only below the
# work directory. NO_MUTANTS=1 runs the scenarios only.
set -euo pipefail

root=$1
work=$2
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-gcc}
cflags=(-std=c11 -Wall -Wextra -Werror -pedantic -D_POSIX_C_SOURCE=200809L)
runtime_scenarios=(
  init_once init_claim_fails core_clock_epoch lock_order saved_refused saved_bounds
  saved_replace_wipes saved_names saved_forget_wipes busy_probe dhcp_success dhcp_failure_atomic
  dhcp_start_idempotent preinit_guards serial_pairing
)
dispatch_scenarios=(
  direct_on_core0 core1_served_on_core0 switch_target_wiped clients_capped caps_and_holder
  void_ops many_in_order timeout_never_runs replacement_after_timeout drop_pending
  unbound_refused poll_off_core0 void_timeout_counted preinit_refused
  close_drops_posted close_keeps_done publish_after_close reopen_refused_in_flight
  taken_abandoned
)

# Each mutant: a label, the target that must catch it (runtime or dispatch), the
# file it edits (relative to firmware/runtime) and a perl substitution. Each
# must make at least one scenario of its target fail.
mutant_label=(
  'saved_bound_off_by_one'
  'forget_keeps_key'
  'dhcp_failure_not_cleaned'
  'probe_fails_open'
  'epoch_zero_handed_out'
  'clients_not_capped'
  'core1_runs_adapter_directly'
  'dhcp_start_not_idempotent'
  'live_table_skips_init_check'
  'unpaired_unlock_releases'
  'close_clobbers_done'
  'close_no_drop'
  'publish_no_recheck'
  'poll_ignores_admission'
  'inflight_not_counted'
  'abandon_writes_done'
  'taken_wait_unbounded'
)
mutant_target=(runtime runtime runtime runtime runtime dispatch dispatch runtime dispatch runtime
  dispatch dispatch dispatch dispatch dispatch dispatch dispatch)
mutant_file=(
  znet_radio_runtime.c znet_radio_runtime.c znet_radio_runtime.c znet_radio_runtime.c
  znet_radio_runtime.c znet_radio_dispatch.c znet_radio_dispatch.c znet_radio_runtime.c znet_radio_dispatch.c znet_radio_runtime.c
  znet_radio_dispatch.c znet_radio_dispatch.c znet_radio_dispatch.c znet_radio_dispatch.c znet_radio_dispatch.c znet_radio_dispatch.c znet_radio_dispatch.c
)
mutant_edit=(
  's/ssid_len > ZRB_SAVED_SSID_MAX \|\|/ssid_len > ZRB_SAVED_SSID_MAX + 1u ||/'
  's/    wipe\(R\.saved_key, sizeof R\.saved_key\);\n//'
  's/    if \(status != 0\) \{\n        dhcp_server_deinit\(&R\.dhcp\);\n    \}/    if (0) {\n        dhcp_server_deinit(&R.dhcp);\n    }/'
  's/        bits \|= ZNX_RADIO_PROBE_TRIAL \| ZNX_RADIO_PROBE_WRITING; \/\/ fail closed/        (void)0; \/\/ fail open/'
  's/    if \(\+\+R\.epoch == 0\) \{\n        \+\+R\.epoch;\n    \}\n/    ++R.epoch;\n/'
  's/    if \(cap > ZNR_CLIENTS_MAX\) \{\n        cap = ZNR_CLIENTS_MAX;\n    \}\n//'
  's/static bool on_hw_core\(void\) \{\n    return zrb_core\(\) == ZRB_HW_CORE;/static bool on_hw_core(void) {\n    return 1;/'
  's/    if \(R\.dhcp_up\) \{/    if (0) {/'
  's/return zrb_ready\(\) \? znr_radio_service_table\(\) : NULL;/return znr_radio_service_table();/'
  's/    if \(!R\.serial_held\) \{/    if (0) {/'
  's/    if \(st == ST_POSTED && state_cas\(ST_POSTED, ST_IDLE\)\) \{/    if ((st == ST_POSTED || st == ST_DONE) && (state_cas(ST_POSTED, ST_IDLE) || state_cas(ST_DONE, ST_IDLE))) {/'
  's/    if \(st == ST_POSTED && state_cas\(ST_POSTED, ST_IDLE\)\) \{/    if (0) {/'
  's/    if \(!atomic_load_explicit\(&M\.admit, memory_order_seq_cst\)\) \{\n        \/\/ Retract\./    if (0) {\n        \/\/ Retract./'
  's/    if \(!atomic_load_explicit\(&M\.admit, memory_order_seq_cst\)\) \{\n        return;/    if (0) {\n        return;/'
  's/    atomic_fetch_add_explicit\(&M\.inflight, 1, memory_order_seq_cst\);/    (void)0;/; s/    atomic_fetch_sub_explicit\(&M\.inflight, 1, memory_order_seq_cst\);/    (void)0;/'
  's/        atomic_store_explicit\(&M\.state, ST_IDLE, memory_order_seq_cst\);/        atomic_store_explicit(&M.state, ST_DONE, memory_order_seq_cst);/'
  's/\} else if \(time_reached\(now, taken_deadline\)\) \{/} else if (time_reached(now, taken_deadline) \&\& taken_seen \&\& 0) {/'
)

# The tree is a copy of the directories the tests read, laid out as in the
# repository, so the relative includes of the test files resolve.
tree=$work/tree
rm -rf "$tree"
mkdir -p "$tree/firmware/net" "$tree/firmware/runtime" "$tree/experiment/netnative/test/native/radio_runtime"
cp --no-preserve=mode "$root"/firmware/net/*.h "$tree/firmware/net/"
cp --no-preserve=mode "$root/firmware/runtime/znet_radio_runtime.c" "$root/firmware/runtime/znet_radio_runtime.h" \
  "$root/firmware/runtime/znet_radio_board.h" \
  "$root/firmware/runtime/znet_radio_dispatch.c" "$root/firmware/runtime/znet_radio_dispatch.h" \
  "$root/firmware/runtime/znet_radio.h" "$root/firmware/runtime/znet_radio_service.h" \
  "$tree/firmware/runtime/"
cp -R --no-preserve=mode "$here/." "$tree/experiment/netnative/test/native/radio_runtime/"
chmod -R u+w "$tree"
test_dir=$tree/experiment/netnative/test/native/radio_runtime

# The runtime test: its stubs first, so the cyw43.h and pico headers are the stubs.
build_runtime() {
  local exe=$1
  "$cc" "${cflags[@]}" -I "$test_dir/stub" -I "$tree/firmware/net" \
    -o "$exe" "$test_dir/runtime_test.c" -lpthread
}

# The dispatch test: the N86 and N87 stubs of the py and cyw43 types, the net
# headers, and a 50 ms core 0 wait so a timeout scenario stays quick.
build_dispatch() {
  local exe=$1
  "$cc" "${cflags[@]}" -DZRD_WAIT_MS=50 -DZRD_TAKEN_WAIT_MS=50 -I "$here/../radio_board/stub" -I "$here/../radio_service/stub" \
    -I "$tree/firmware/net" -I "$tree/firmware/runtime" \
    -o "$exe" "$test_dir/dispatch_test.c" -lpthread
}

# Runs every scenario of the test program $1 (its scenario list is $2...), logging
# to $work. Returns 1 on the first failing scenario, after printing its log.
run_all() {
  local exe=$1 tag=$2 s
  shift 2
  for s in "$@"; do
    if ! timeout 60 "$exe" "$s" > "$work/log-$tag-$s" 2>&1; then
      cat "$work/log-$tag-$s"
      return 1
    fi
    cat "$work/log-$tag-$s"
  done
}

status=0
build_runtime "$work/runtime"
echo "ok   runtime binding and its test built with -Wall -Wextra -Werror -pedantic"
build_dispatch "$work/dispatch"
echo "ok   core 0 dispatch and its test built with -Wall -Wextra -Werror -pedantic"

# The DHCP owner guard (znet_radio_runtime.c): the pinned driver's stock netutils
# server (CYW43_NETUTILS=1) collides with this server on port 67, so the runtime
# refuses to compile with it unless the image has disabled it. Compile-only checks.
runtime_src=$tree/firmware/runtime/znet_radio_runtime.c
syntax_runtime() {
  "$cc" "${cflags[@]}" -fsyntax-only -I "$test_dir/stub" -I "$tree/firmware/net" "$@" "$runtime_src"
}
if syntax_runtime -DCYW43_NETUTILS=1 > "$work/netutils.log" 2>&1; then
  echo "FAIL CYW43_NETUTILS=1 without ZRB_STOCK_AP_DHCP_OFF compiled"
  status=1
elif ! grep -q "second AP DHCP server" "$work/netutils.log"; then
  echo "FAIL the refusal does not name the port 67 collision"
  cat "$work/netutils.log"
  status=1
else
  echo "ok   CYW43_NETUTILS=1 without ZRB_STOCK_AP_DHCP_OFF is refused at compile time"
fi
if syntax_runtime -DCYW43_NETUTILS=1 -DZRB_STOCK_AP_DHCP_OFF=1 && syntax_runtime -DCYW43_NETUTILS=0; then
  echo "ok   the runtime compiles with ZRB_STOCK_AP_DHCP_OFF set, and with CYW43_NETUTILS=0"
else
  echo "FAIL the runtime does not compile with the DHCP owner guard satisfied"
  status=1
fi

if run_all "$work/runtime" clean "${runtime_scenarios[@]}"; then
  echo "ok   all ${#runtime_scenarios[@]} runtime scenarios pass"
else
  echo "FAIL runtime scenarios"
  status=1
fi
if run_all "$work/dispatch" clean "${dispatch_scenarios[@]}"; then
  echo "ok   all ${#dispatch_scenarios[@]} dispatch scenarios pass (core 1 threads, core 0 polling)"
else
  echo "FAIL dispatch scenarios"
  status=1
fi

if [ "${NO_MUTANTS:-0}" != 1 ] && [ "$status" -eq 0 ]; then
  for m in "${!mutant_edit[@]}"; do
    src=$tree/firmware/runtime/${mutant_file[m]}
    original=$work/original-${mutant_file[m]}
    cp "$tree/firmware/runtime/${mutant_file[m]}" "$original"
    perl -0pi -e "${mutant_edit[m]}" "$src"
    if cmp -s "$src" "$original"; then
      echo "FAIL mutant ${mutant_label[m]} did not apply"
      status=1
      cp "$original" "$src"
      continue
    fi
    if [ "${mutant_target[m]}" = runtime ]; then
      build_runtime "$work/mutant$m" || { echo "FAIL mutant ${mutant_label[m]} does not build"; status=1; cp "$original" "$src"; continue; }
      scen=("${runtime_scenarios[@]}")
      exe=$work/mutant$m
    else
      build_dispatch "$work/mutant$m" || { echo "FAIL mutant ${mutant_label[m]} does not build"; status=1; cp "$original" "$src"; continue; }
      scen=("${dispatch_scenarios[@]}")
      exe=$work/mutant$m
    fi
    if run_all "$exe" "m$m" "${scen[@]}" > "$work/mutant$m.log" 2>&1; then
      echo "FAIL mutant ${mutant_label[m]} was not caught"
      status=1
    else
      echo "ok   mutant $((m + 1)) caught: ${mutant_label[m]}"
    fi
    cp "$original" "$src"
  done
fi

if [ "$status" -eq 0 ]; then
  echo "radio runtime host tests: ok"
fi
exit "$status"
