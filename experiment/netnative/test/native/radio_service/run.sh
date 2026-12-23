#!/usr/bin/env bash
# N86: the production radio service adapter (firmware/runtime/znet_radio_service.c)
# over the production radio rules (the N84 FFI, firmware/src/net, built with
# --cfg zeniba_radio_ffi) and fake board ports. Each scenario runs in its own
# process. Then each mutant below is planted in a copy of the adapter and must
# make at least one scenario fail.
#
# usage: run.sh <repository root> <work directory>
#
# Needs rustc and a C compiler (CC, default gcc) on PATH. Writes only below the
# work directory. NO_MUTANTS=1 runs the scenarios only.
set -euo pipefail

root=$1
work=$2
here=$(cd "$(dirname "$0")" && pwd)
cc=${CC:-gcc}
cflags=(-std=c11 -Wall -Wextra -Werror -pedantic -D_POSIX_C_SOURCE=200809L)
scenarios=(
  init_once open_hotspot protected_hotspot protected_never_open
  takeover_live_station failed_setup_rollback failed_setup_offline
  release_quiescence owner_stop_quiescence vm_reset busy_perm_pins
  reentry_busy async_start scan_drain_abort failed_cleanup_reboots
  driver_answer_mismatch configure_disruptive async_key_wiped
  async_stop_station_target async_stop_protected_key second_switch_keeps_target
  stop_wait_control owner_stop_keeps_wait release_keeps_wait force_stop_keeps_wait
  reset_replaces_wait
  publish_dedupe settings_holds_entries idle_step_takes_no_admission radio_transition_refuses_settings sync_switch_releases
  drain_wait_holds_admission rejected_answer_keeps_ticking
)

# Each mutant: a label, and a perl substitution on the adapter copy. Each must
# make at least one scenario fail.
mutant_label=(
  'no_reentry_guard'
  'saved_selection_uses_wiped_target'
  'target_not_wiped_after_start'
  'failed_setup_published_ok'
  'start_mismatch_becomes_up'
  'country_change_not_disruptive'
  'finish_wipes_while_switching'
  'refused_switch_wipes_staged_target'
  'settle_clears_wait_on_none'
  'report_leaves_wait_open'
  'transition_ignores_admission'
  'idle_step_admitted'
  'action_not_an_open_switch'
  'leave_ends_admission_early'
  'report_keeps_admission'
)
mutant_edit=(
  's/if \(R\.in_call && R\.owner == me\) \{/if (0) {/'
  's/return R\.target\.kind == ZNR_TARGET_STATION \? &R\.target : &saved_selection;/return (void)&saved_selection, \&R.target;/'
  's/        if \(is_start\(act\.kind\)\) \{\n            wipe_target\(\);\n        \}/        if (is_start(act.kind)) {\n        }/'
  's/st = ZN_STATUS_IO;/st = ZN_STATUS_OK;/'
  's/ev->kind = ZNX_RADIO_EV_STATION_FAILED;/ev->kind = ZNX_RADIO_EV_STATION_UP;/'
  's/uint8_t disruptive = \(config->fields & ZNR_CONFIG_COUNTRY\) != 0 \? 1 : 0;/uint8_t disruptive = 0;/'
  's/static void finish_switch\(void\) \{\n/static void finish_switch(void) {\n    wipe_target();\n/'
  's/    rc = znx_radio_switch\(/    memcpy(\&R.target, target, sizeof R.target);\n    rc = znx_radio_switch(/; s/        R\.stats\.refused\+\+;/        wipe_target();\n        R.stats.refused++;/'
  's/static void carry\(znx_radio_action_t act\) \{\n/static void carry(znx_radio_action_t act) {\n    R.waiting = false;\n/'
  's/    R\.waiting = false;\n    R\.switch_open = false;/    R.switch_open = false;/'
  's/    if \(transition && !znr_adm_radio_begin\(\)\) \{/    if (transition \&\& 0 \&\& !znr_adm_radio_begin()) {/'
  's/    if \(enter\(false\) != ZNR_OK\) \{(\n        return;\n    \}\n    if \(!transition_active)/    if (enter(true) != ZNR_OK) {$1/'
  's/        R\.waiting = true;\n        R\.switch_open = true;/        R.waiting = true;/'
  's/    if \(!transition_active\(\)\) \{\n        znr_adm_radio_end\(\);/    if (!transition_active() || 1) {\n        znr_adm_radio_end();/'
  's/    R\.switch_open = false;\n    wipe_target\(\);/    wipe_target();/'
)

# The adapter's includes are relative to firmware/runtime, so the tree is a
# copy of the directories it reads, laid out as in the repository.
tree=$work/tree
rm -rf "$tree"
mkdir -p "$tree/firmware/net" "$tree/firmware/runtime" "$tree/firmware/src"
cp --no-preserve=mode "$root/firmware/net/net_abi.h" "$root/firmware/net/radio_rules.h" "$tree/firmware/net/"
cp -R --no-preserve=mode "$root/firmware/src/net" "$tree/firmware/src/net"
cp --no-preserve=mode "$root/firmware/runtime/znet_radio.h" "$root/firmware/runtime/znet_radio_service.h" \
  "$root/firmware/runtime/znet_radio_service.c" "$tree/firmware/runtime/"
# N91: the station admission the adapter takes, and the Settings refusal types it names.
cp --no-preserve=mode "$root/firmware/runtime/znet_radio_admission.h" \
  "$root/firmware/runtime/znet_radio_admission.c" "$root/firmware/runtime/zeniba_wifi_native.h" \
  "$tree/firmware/runtime/"
chmod -R u+w "$tree"

# Builds the radio rules staticlib from the Rust sources under $1 into $2.
build_rules() {
  local net=$1 out=$2
  mkdir -p "$out"
  sed "s|@NET@|$net|g" "$here/../radio_ffi/harness.rs.in" > "$out/lib.rs"
  # The opt-in that exports the radio FFI; the native image does not set it.
  rustc --edition 2024 --crate-type staticlib -C panic=abort -O \
    --cfg zeniba_radio_ffi -o "$out/libradio_ffi.a" "$out/lib.rs"
}

# Builds the test program: the adapter at $1 against the rules library $2.
build_test() {
  local adapter=$1 lib=$2 exe=$3
  "$cc" "${cflags[@]}" -I "$here/stub" -I "$tree/firmware/net" -I "$tree/firmware/runtime" \
    -o "$exe" "$here/service.c" "$adapter" "$tree/firmware/runtime/znet_radio_admission.c" "$lib" \
    -lpthread -ldl -lm
}

# Runs every scenario with the test program $1, logging to $work. Returns 1 on
# the first failing scenario, after printing its log.
run_all() {
  local exe=$1 s
  for s in "${scenarios[@]}"; do
    if ! "$exe" "$s" > "$work/log-$s" 2>&1; then
      cat "$work/log-$s"
      return 1
    fi
    cat "$work/log-$s"
  done
}

status=0
build_rules "$tree/firmware/src/net" "$work/clean"
echo "ok   radio rules library from the production FFI (zeniba_radio_ffi)"
build_test "$tree/firmware/runtime/znet_radio_service.c" "$work/clean/libradio_ffi.a" "$work/service"
echo "ok   adapter and test built with -Wall -Wextra -Werror -pedantic"

if run_all "$work/service"; then
  echo "ok   all ${#scenarios[@]} scenarios pass against the production adapter"
else
  echo "FAIL scenarios against the production adapter"
  status=1
fi

if [ "${NO_MUTANTS:-0}" != 1 ] && [ "$status" -eq 0 ]; then
  adapter=$tree/firmware/runtime/znet_radio_service.c
  original=$work/adapter-original.c
  cp "$adapter" "$original"
  for m in "${!mutant_edit[@]}"; do
    cp "$original" "$adapter"
    perl -0pi -e "${mutant_edit[m]}" "$adapter"
    if cmp -s "$adapter" "$original"; then
      echo "FAIL mutant ${mutant_label[m]} did not apply"
      status=1
      continue
    fi
    if ! build_test "$adapter" "$work/clean/libradio_ffi.a" "$work/mutant$m"; then
      echo "FAIL mutant ${mutant_label[m]} does not build"
      status=1
      continue
    fi
    if run_all "$work/mutant$m" > "$work/mutant$m.log" 2>&1; then
      echo "FAIL mutant ${mutant_label[m]} was not caught"
      status=1
    else
      echo "ok   mutant $((m + 1)) caught: ${mutant_label[m]}"
    fi
  done
  cp "$original" "$adapter"
fi

if [ "$status" -eq 0 ]; then
  echo "radio service adapter host tests: ok"
fi
exit "$status"
