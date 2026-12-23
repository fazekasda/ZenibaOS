#!/usr/bin/env bash
# N89: the production radio lifecycle (firmware/runtime/znet_radio_lifecycle.c)
# over the N88 runtime and dispatch, with fake board, service, Settings and clock
# (fakes.c). Each scenario runs in its own process; a core 1 caller is a real
# thread. The lifecycle is built with ZNR_RADIO_LIFECYCLE=1 here; the gate-0 and
# gate-1 compile checks of the Settings hooks run as well. Then each mutant below
# is planted in a copy of the lifecycle source and must make at least one
# scenario fail.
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
scenarios=(
  boot_order resume_after_quiesce resume_refusals resume_not_quiet_fails_closed
  init_fails_closed board_fails_closed boot_refused_off_core0 boot_twice_refused
  poll_serves_core1_on_core0 poll_off_core0_noop poll_gap quiesce_order quiesce_drops_posted
  quiesce_off_core0_refused quiesce_before_boot vm_reset_core0 saved_record_sync
  saved_changed_forgets settings_busy_bits unbound_settings_fail_closed
  partial_boot_no_service partial_boot_service_up_drives async_completion
  async_timeout_fails_closed quiesce_retry_after_incomplete racing_posts_after_close
  vm_reset_racing_post vm_reset_partial_boot vm_reset_stuck_caller_fails_closed
  quiesce_stuck_caller_before_boot_fails_closed
  pending_copy_wiped_by_quiesce pending_copy_wiped_by_failed_quiesce pending_copy_wiped_by_vm_reset
  pending_copy_kept_by_refused_quiesce pending_copy_kept_by_refused_vm_reset
  pending_copy_wiped_by_preboot_quiesce pending_copy_wiped_by_failed_vm_reset
  vm_reset_armed_copy_forgets_record vm_reset_unstaged_forgets_record vm_reset_no_copy_keeps_record
  quiesce_armed_copy_forgets_record quiesce_unstaged_forgets_record quiesce_no_copy_keeps_record
)

# Each mutant: a label and a perl substitution on znet_radio_lifecycle.c.
mutant_label=(
  'board_start_after_bind'
  'failed_init_keeps_table'
  'quiesce_force_before_owners'
  'quiesce_admission_open'
  'refused_record_keeps_old'
  'writing_bit_dropped'
  'quiesce_stays_bound'
  'quiet_not_driven'
  'partial_boot_trusts_unbound'
  'preboot_reopen_ignored'
  'reset_wait_ignored'
  'fail_teardown_not_stopped'
  'quiesce_keeps_pending_copy'
  'vm_reset_keeps_pending_copy'
  'wipe_without_port_lock'
  'failed_teardown_keeps_pending_copy'
  'refused_quiesce_wipes_pending_copy'
  'refused_vm_reset_wipes_pending_copy'
  'preboot_quiesce_keeps_pending_copy'
  'failed_vm_reset_keeps_pending_copy'
  'wipe_without_port_unlock'
  'wipe_never_forgets_record'
  'wipe_always_forgets_record'
  'forget_after_unlock'
  'drop_after_unlock'
  'resume_without_proof'
  'resume_keeps_old_rules'
  'resume_ignores_quiet'
  'failed_teardown_can_resume'
  'resume_before_reset'
)
mutant_edit=(
  's/(    znr_radio_runtime_bind_settings\(znr_lifecycle_settings_busy\);\n    L\.board_called = true;\n)(    int rc = znr_radio_board_start\(\);\n)/$1    znr_bind(znr_radio_dispatch_table(), NULL);\n$2/'
  's/    znr_bind\(NULL, NULL\); \/\/ fail closed: whatever was bound before is removed/    (void)0;/'
  's/(    for \(size_t i = 0; i < n; i\+\+\) \{\n        s->owner_stopped\(NULL, owners\[i\]\.slot, owners\[i\]\.generation\);\n    \}\n)(    s->force_stop\(NULL, cause\);\n)/$2$1/'
  's/    if \(!znr_radio_dispatch_close\(\)\) \{\n        return fail_teardown\(\);\n    \}\n    if \(!L\.board_called\) \{/    if (0) {\n        return fail_teardown();\n    }\n    if (!L.board_called) {/'
  's/    \/\/ A refused record must not leave the previous selection behind\.\n    znr_radio_runtime_forget_selection\(\);/    (void)0;/'
  's/    if \(zpv_writing\(\) != 0\) \{/    if (0) {/'
  's/    znr_bind\(NULL, NULL\);\n    L\.bound = false;\n    L\.stopped = true;/    L.bound = false;\n    L.stopped = true;/'
  's/    if \(!drive_to_quiet\(\)\) \{/    if (!true \&\& !drive_to_quiet()) {/'
  's/        return fail_teardown\(\);\n    \}\n    for \(size_t i = 0; i < n; i\+\+\) \{/        znr_bind(NULL, NULL);\n        L.bound = false;\n        return true;\n    }\n    for (size_t i = 0; i < n; i++) {/'
  's/        if \(!znr_radio_dispatch_reopen\(ZNR_LIFECYCLE_IDLE_MS\)\) \{\n            return fail_teardown\(\);\n        \}\n        return true;/        (void)znr_radio_dispatch_reopen(ZNR_LIFECYCLE_IDLE_MS);\n        return true;/'
  's/    if \(!znr_radio_dispatch_wait_idle\(ZNR_LIFECYCLE_IDLE_MS\)\) \{\n        L\.stats\.vm_reset_incomplete\+\+;\n        return fail_teardown\(\);\n    \}/    (void)0;/'
  's/    L\.stopped = true;\n    L\.stats\.quiesce_incomplete\+\+;/    L.stats.quiesce_incomplete++;/'
  's/    bool ok = quiesce_steps\(owners, n, cause\);\n    wipe_pending_join\(\);/    bool ok = quiesce_steps(owners, n, cause);/'
  's/    bool ok = vm_reset_steps\(\);\n    wipe_pending_join\(\);/    bool ok = vm_reset_steps();/'
  's/static void wipe_pending_join\(void\) \{\n    zwn_port_lock\(\);/static void wipe_pending_join(void) {/'
  's/    bool ok = quiesce_steps\(owners, n, cause\);\n    wipe_pending_join\(\);/    bool ok = quiesce_steps(owners, n, cause);\n    if (ok) {\n        wipe_pending_join();\n    }/'
  's/(bool znr_lifecycle_quiesce\(const znr_lifecycle_owner_t \*owners, size_t n, uint8_t cause\) \{\n)/$1    wipe_pending_join();\n/'
  's/(bool znr_lifecycle_vm_reset\(void\) \{\n)/$1    wipe_pending_join();\n/'
  's/    bool ok = quiesce_steps\(owners, n, cause\);\n    wipe_pending_join\(\);/    bool ok = quiesce_steps(owners, n, cause);\n    if (L.board_called) {\n        wipe_pending_join();\n    }/'
  's/    bool ok = vm_reset_steps\(\);\n    wipe_pending_join\(\);/    bool ok = vm_reset_steps();\n    if (ok) {\n        wipe_pending_join();\n    }/'
  's/        forget_joined\(\);\n    \}\n    zwn_port_unlock\(\);/        forget_joined();\n    }/'
  's/    if \(pending\) \{\n        forget_joined\(\);\n    \}/    (void)pending;/'
  's/    if \(pending\) \{\n        forget_joined\(\);/    if (pending || 1) {\n        forget_joined();/'
  's/    if \(pending\) \{\n        forget_joined\(\);\n    \}\n    zwn_port_unlock\(\);\n/    zwn_port_unlock();\n    if (pending) {\n        forget_joined();\n    }\n/'
  's/(    znr_saved_join_drop\(&pending_join\);\n)(    if \(pending\) \{\n        forget_joined\(\);\n    \}\n    zwn_port_unlock\(\);\n)/$2$1/'
  's/ \|\| L\.bound \|\| !L\.quiet\) \{/ || L.bound) {/'
  's/    s->reset\(NULL\);\n    if \(!drive_to_quiet/    if (!drive_to_quiet/'
  's/    if \(!drive_to_quiet\(\) \|\| /    if (/'
  's/    L\.quiet = false; \/\/ no resume either: only a reboot helps\n//; s/    L\.quiet = false; \/\/ a new teardown must prove it again\n//'
  's/(    s->reset\(NULL\);\n)(    if \(!drive_to_quiet\(\) .*?\n    \}\n    znr_bind\(znr_radio_dispatch_table\(\), NULL\);\n)/$2$1/s'
)

# The tree is the directories the test reads, laid out as in the repository.
tree=$work/tree
rm -rf "$tree"
mkdir -p "$tree/firmware/net" "$tree/firmware/runtime" "$tree/experiment/netnative/test/native"
cp --no-preserve=mode "$root"/firmware/net/*.h "$tree/firmware/net/"
for f in znet_radio_lifecycle.c znet_radio_lifecycle.h znet_radio_runtime.c znet_radio_runtime.h \
  znet_radio_dispatch.c znet_radio_dispatch.h znet_radio.h znet_radio_board.h znet_radio_service.h \
  zeniba_wifi_native.h znet_saved_join.c znet_saved_join.h; do
  cp --no-preserve=mode "$root/firmware/runtime/$f" "$tree/firmware/runtime/"
done
chmod -R u+w "$tree"
src=$tree/firmware/runtime
stubs=$root/experiment/netnative/test/native
inc=(-I "$stubs/radio_runtime/stub" -I "$stubs/radio_service/stub" -I "$tree/firmware/net" -I "$tree/firmware/runtime")

# The objects of one build. The lifecycle is built with its gate on; the core 0
# dispatch with a 50 ms core 1 wait so a timeout scenario stays quick. A failed step
# fails the build: the mutant loop calls this inside a condition, where set -e is off,
# so each step is chained (N93 follow-up). A mutant that does not compile is then
# reported, never counted as caught.
# The link wraps the record forget and the copy drop (-Wl,--wrap), so the fakes see
# whether each runs with the port lock held (N93 review).
build() {
  local exe=$1 lifecycle_src=$2
  local obj=$work/obj.$$ rc=0
  rm -f "$exe"
  mkdir -p "$obj"
  {
    "$cc" "${cflags[@]}" -DZRD_WAIT_MS=50 "${inc[@]}" -c "$src/znet_radio_runtime.c" -o "$obj/runtime.o" &&
    "$cc" "${cflags[@]}" -DZRD_WAIT_MS=50 -DZRD_TAKEN_WAIT_MS=50 -include "$here/hook_seam.h" "${inc[@]}" \
      -c "$src/znet_radio_dispatch.c" -o "$obj/dispatch.o" &&
    "$cc" "${cflags[@]}" -DZNR_RADIO_LIFECYCLE=1 "${inc[@]}" -c "$src/znet_saved_join.c" -o "$obj/saved_join.o" &&
    "$cc" "${cflags[@]}" -DZNR_RADIO_LIFECYCLE=1 "${inc[@]}" -c "$lifecycle_src" -o "$obj/lifecycle.o" &&
    "$cc" "${cflags[@]}" -DZNR_RADIO_LIFECYCLE=1 "${inc[@]}" -c "$here/fakes.c" -o "$obj/fakes.o" &&
    "$cc" "${cflags[@]}" -DZNR_RADIO_LIFECYCLE=1 "${inc[@]}" -I "$here" -c "$here/lifecycle_test.c" -o "$obj/test.o" &&
    "$cc" -o "$exe" "$obj/runtime.o" "$obj/dispatch.o" "$obj/saved_join.o" "$obj/lifecycle.o" "$obj/fakes.o" "$obj/test.o" \
      -Wl,--wrap=znr_radio_runtime_forget_selection,--wrap=znr_saved_join_drop -lpthread
  } || rc=1
  rm -rf "$obj"
  return "$rc"
}

# Runs every scenario of the program $1, logging to $work. Returns 1 on the first
# failing scenario, after printing its log.
run_all() {
  local exe=$1 tag=$2 s
  for s in "${scenarios[@]}"; do
    if ! timeout 60 "$exe" "$s" > "$work/log-$tag-$s" 2>&1; then
      cat "$work/log-$tag-$s"
      return 1
    fi
    cat "$work/log-$tag-$s"
  done
}

status=0
build "$work/lifecycle" "$src/znet_radio_lifecycle.c"
echo "ok   lifecycle, runtime, dispatch and fakes built with -Wall -Wextra -Werror -pedantic"

# The gate. With ZNR_RADIO_LIFECYCLE=0 the lifecycle file has no content and the
# Settings hooks expand to nothing; with 1 they are real calls. Both must compile.
if "$cc" "${cflags[@]}" -DZNR_RADIO_LIFECYCLE=0 "${inc[@]}" -fsyntax-only "$src/znet_radio_lifecycle.c" \
  && "$cc" "${cflags[@]}" -DZNR_RADIO_LIFECYCLE=0 "${inc[@]}" -fsyntax-only "$here/hook_check.c" \
  && "$cc" "${cflags[@]}" -DZNR_RADIO_LIFECYCLE=1 "${inc[@]}" -fsyntax-only "$here/hook_check.c"; then
  echo "ok   the Settings hooks compile with the gate off and on"
else
  echo "FAIL the Settings hooks do not compile with the gate off or on"
  status=1
fi

if run_all "$work/lifecycle" clean; then
  echo "ok   all ${#scenarios[@]} lifecycle scenarios pass"
else
  echo "FAIL lifecycle scenarios"
  status=1
fi

if [ "${NO_MUTANTS:-0}" != 1 ] && [ "$status" -eq 0 ]; then
  original=$work/original-lifecycle.c
  cp "$src/znet_radio_lifecycle.c" "$original"
  for m in "${!mutant_edit[@]}"; do
    perl -0pi -e "${mutant_edit[m]}" "$src/znet_radio_lifecycle.c"
    if cmp -s "$src/znet_radio_lifecycle.c" "$original"; then
      echo "FAIL mutant ${mutant_label[m]} did not apply"
      status=1
      cp "$original" "$src/znet_radio_lifecycle.c"
      continue
    fi
    if ! build "$work/mutant$m" "$src/znet_radio_lifecycle.c" > "$work/mutant$m.build" 2>&1; then
      echo "FAIL mutant ${mutant_label[m]} does not build"
      cat "$work/mutant$m.build"
      status=1
    elif run_all "$work/mutant$m" "m$m" > "$work/mutant$m.log" 2>&1; then
      echo "FAIL mutant ${mutant_label[m]} was not caught"
      status=1
    else
      echo "ok   mutant $((m + 1)) caught: ${mutant_label[m]}"
    fi
    cp "$original" "$src/znet_radio_lifecycle.c"
  done
fi

if [ "$status" -eq 0 ]; then
  echo "radio lifecycle host tests: ok"
fi
exit "$status"
