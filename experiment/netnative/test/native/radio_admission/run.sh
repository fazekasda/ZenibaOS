#!/usr/bin/env bash
# N91: station admission (firmware/runtime/znet_radio_admission.c) on its own:
# the radio transition and the Settings station calls exclude each other in both
# directions, the refusals change nothing, and the race windows are ordered by a
# seam, not timed. Each scenario runs in its own process. A last scenario runs
# real threads on both sides. Then each mutant below is planted in a copy of the
# admission source and must make at least one scenario fail.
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
  radio_then_settings_refused settings_then_radio_refused settings_nests
  leave_without_enter_is_noop radio_admission_idempotent refusal_changes_nothing
  refusal_contract stats_count race_settings_in_radio_window race_radio_in_settings_window
  concurrent_exclusion
)

# Each mutant: a label and a perl substitution on the admission source.
mutant_label=(
  'settings_ignores_radio'
  'radio_ignores_settings'
  'radio_store_not_cas'
  'settings_store_not_cas'
  'radio_end_keeps_admission'
  'radio_not_idempotent'
  'leave_underflows'
  'refusal_text_empty'
  'outcome_not_refused'
  'refusal_not_counted'
)
mutant_edit=(
  's/if \(\(w & ADM_RADIO\) != 0 \|\| \(w \/ ADM_ONE_SETTINGS\) >= ADM_SETTINGS_MAX\) \{/if ((w \/ ADM_ONE_SETTINGS) >= ADM_SETTINGS_MAX) {/'
  's/        if \(\(w \/ ADM_ONE_SETTINGS\) != 0\) \{\n            bump\(&n_radio_refused\);/        if (0) {\n            bump(&n_radio_refused);/'
  's/        if \(atomic_compare_exchange_weak\(&word, &w, w \| ADM_RADIO\)\) \{/        atomic_store(&word, w | ADM_RADIO);\n        if (1) {/'
  's/        if \(atomic_compare_exchange_weak\(&word, &w, w \+ ADM_ONE_SETTINGS\)\) \{/        atomic_store(&word, w + ADM_ONE_SETTINGS);\n        if (1) {/'
  's/    atomic_fetch_and\(&word, ~ADM_RADIO\);/    (void)0;/'
  's/        if \(\(w & ADM_RADIO\) != 0\) \{\n            return true;/        if (0) {\n            return true;/'
  's/        if \(\(w \/ ADM_ONE_SETTINGS\) == 0\) \{\n            return; \/\/ no count held: nothing to give back/        if (0) {\n            return;/'
  's/    err->len = \(uint16_t\)\(sizeof REFUSED_TEXT - 1\);\n    memcpy\(err->text/    err->len = 0;\n    memcpy(err->text/'
  's/    out->state = ZWN_REFUSED;/    out->state = ZWN_FAILED;/'
  's/            bump\(&n_radio_refused\);\n            return false;/            return false;/'
)

# The tree is the files the test reads, laid out as in the repository.
tree=$work/tree
rm -rf "$tree"
mkdir -p "$tree/firmware/runtime"
cp --no-preserve=mode "$root/firmware/runtime/znet_radio_admission.c" \
  "$root/firmware/runtime/znet_radio_admission.h" "$root/firmware/runtime/zeniba_wifi_native.h" \
  "$root/firmware/runtime/znet_radio_lifecycle.h" \
  "$root/firmware/runtime/znet_saved_join.c" "$root/firmware/runtime/znet_saved_join.h" \
  "$tree/firmware/runtime/"
chmod -R u+w "$tree"
src=$tree/firmware/runtime
inc=(-I "$src" -I "$here")

# The admission source is built with the race seam; the production build has
# none, so it is checked separately with no seam header. A failed step fails the
# build: the mutant loop calls this inside a condition, where set -e is off, so each
# step is chained (N93 review). A mutant that does not compile is then reported,
# never counted as caught.
build() {
  local exe=$1 admission_src=$2
  local obj=$work/obj.$$ rc=0
  rm -f "$exe"
  mkdir -p "$obj"
  {
    "$cc" "${cflags[@]}" -include "$here/hook_seam.h" "${inc[@]}" -c "$admission_src" -o "$obj/admission.o" &&
    "$cc" "${cflags[@]}" "${inc[@]}" -c "$here/admission_test.c" -o "$obj/test.o" &&
    "$cc" -o "$exe" "$obj/admission.o" "$obj/test.o" -lpthread
  } || rc=1
  rm -rf "$obj"
  return "$rc"
}

# Runs every scenario of the program $1, logging to $work. Returns 1 on the first
# failing scenario, after printing its log.
run_all() {
  local exe=$1 tag=$2 s
  for s in "${scenarios[@]}"; do
    if ! timeout 120 "$exe" "$s" > "$work/log-$tag-$s" 2>&1; then
      cat "$work/log-$tag-$s"
      return 1
    fi
    cat "$work/log-$tag-$s"
  done
}

status=0
build "$work/admission" "$src/znet_radio_admission.c"
echo "ok   admission and test built with -Wall -Wextra -Werror -pedantic"

# The production source compiles with no seam: the race point is then empty.
if "$cc" "${cflags[@]}" "${inc[@]}" -fsyntax-only "$src/znet_radio_admission.c"; then
  echo "ok   the admission source compiles without the race seam"
else
  echo "FAIL the admission source does not compile without the race seam"
  status=1
fi

if run_all "$work/admission" clean; then
  echo "ok   all ${#scenarios[@]} admission scenarios pass"
else
  echo "FAIL admission scenarios"
  status=1
fi

# The Settings station wrappers. The region of the real binding between the first
# LK_R definition and the last station wrapper is copied out and compiled with
# fake rules, with the gate off and on. The MicroPython shapes stay out.
src_c=$root/firmware/runtime/zeniba_wifi_native.c
start=$(grep -n '^#define LK_R(' "$src_c" | cut -d: -f1)
end=$(grep -n '^LK_PROFILE_R(int, forget_all' "$src_c" | cut -d: -f1)
if [ -z "$start" ] || [ -z "$end" ]; then
  echo "FAIL the wrapper region of zeniba_wifi_native.c was not found"
  status=1
else
  sed -n "${start},${end}p" "$src_c" > "$work/lk_region.inc"
  "$cc" "${cflags[@]}" -c "$src/znet_radio_admission.c" -o "$work/admission-plain.o"
  for gate in 0 1; do
    if "$cc" "${cflags[@]}" -Wno-unused-function -DZNR_RADIO_LIFECYCLE=$gate -I "$work" "${inc[@]}" \
      -o "$work/settings-gate-$gate" "$here/settings_gate.c" "$work/admission-plain.o" \
      && "$work/settings-gate-$gate" > "$work/settings-gate-$gate.log" 2>&1; then
      cat "$work/settings-gate-$gate.log"
    else
      cat "$work/settings-gate-$gate.log" 2>/dev/null || true
      echo "FAIL Settings station wrappers, gate $gate"
      status=1
    fi
  done
fi

if [ "${NO_MUTANTS:-0}" != 1 ] && [ "$status" -eq 0 ]; then
  original=$work/original-admission.c
  cp "$src/znet_radio_admission.c" "$original"
  for m in "${!mutant_edit[@]}"; do
    perl -0pi -e "${mutant_edit[m]}" "$src/znet_radio_admission.c"
    if cmp -s "$src/znet_radio_admission.c" "$original"; then
      echo "FAIL mutant ${mutant_label[m]} did not apply"
      status=1
      cp "$original" "$src/znet_radio_admission.c"
      continue
    fi
    if ! build "$work/mutant$m" "$src/znet_radio_admission.c" > "$work/mutant$m.build" 2>&1; then
      echo "FAIL mutant ${mutant_label[m]} does not build"
      cat "$work/mutant$m.build"
      status=1
    elif run_all "$work/mutant$m" "m$m" > "$work/mutant$m.log" 2>&1; then
      echo "FAIL mutant ${mutant_label[m]} was not caught"
      status=1
    else
      echo "ok   mutant $((m + 1)) caught: ${mutant_label[m]}"
    fi
    cp "$original" "$src/znet_radio_admission.c"
  done
fi

# Planted defects in the wrapper region itself. Each must make the gated build fail.
if [ "${NO_MUTANTS:-0}" != 1 ] && [ "$status" -eq 0 ] && [ -f "$work/lk_region.inc" ]; then
  region_labels=('settings_call_skips_admission' 'settings_count_not_released'
    'poll_skips_admission' 'join_arms_refused' 'join_arms_without_save'
    'settle_skipped_in_poll' 'profile_hook_after_leave' 'failed_save_keeps_record'
    'attach_keeps_record' 'reset_keeps_record' 'disable_keeps_record'
    'select_always_forgets' 'attach_keeps_pending' 'reset_keeps_pending' 'cancel_settle_skipped'
    'swap_skips_admission' 'swap_refused_no_reboot' 'swap_runs_after_refusal' 'swap_count_not_released')
  region_edits=(
    's/if \(znr_adm_settings_enter\(\)\) \{/if (1) {/g'
    's/znr_adm_settings_leave\(\);/(void)0;/g'
    's/(static int lk_poll\(zwn_op_t \*op\) \{\n    zwn_port_lock\(\);\n    int r = 0;\n    if \()znr_adm_settings_enter\(\)\)/$1 1)/'
    's/ && \(!had \|\| after\.n != before\.n\)\) \{/) { (void)had;/'
    's/save != 0 && r == 0 && after\.phase/r == 0 \&\& after.phase/'
    's/znr_lifecycle_saved_join_settle\(have, t\.n, t\.phase\);/(void)have;/'
    's/after;( +)\\\n( +)znr_adm_settings_leave\(\);( +)\\\n/znr_adm_settings_leave();$1\\\n$2after;$3\\\n/'
    's/ZNR_SAVED_EDIT\(r, select, ssid, sl, key, kl\)\)/if (r == 0) { ZNR_SAVED_EDIT(r, select, ssid, sl, key, kl); })/g'
    's/(real_rules->attach\(service\);\n    )ZNR_SAVED_CHANGED\(\);/$1(void)0;/'
    's/(real_rules->reset\(\);\n    )ZNR_SAVED_CHANGED\(\);/$1(void)0;/'
    's/LK_PROFILE_R\(int, disable, (.*), ZNR_SAVED_CHANGED\(\)\)/LK_PROFILE_R(int, disable, $1, (void)0)/'
    's/ZNR_SAVED_SELECT\(r, ssid, sl\)/ZNR_SAVED_CHANGED()/'
    's/(real_rules->attach\(service\);\n    ZNR_SAVED_CHANGED\(\);\n    )ZNR_SAVED_JOIN_DROP\(\);/$1(void)0;/'
    's/(real_rules->reset\(\);\n    ZNR_SAVED_CHANGED\(\);\n    )ZNR_SAVED_JOIN_DROP\(\);/$1(void)0;/'
    's/(r = real_rules->cancel_join\(out, err\);\n        zwn_trial_t t;\n        memset\(&t, 0, sizeof t\);\n        bool have = real_rules->trial\(&t\) != 0;\n        )znr_lifecycle_saved_join_settle\(have, t\.n, t\.phase\);/$1(void)have;/'
    's/(static bool swap_enter\(void\) \{\n    if \()znr_adm_settings_enter\(\)/$1true/; s/#define SWAP_LEAVE\(\) znr_adm_settings_leave\(\)/#define SWAP_LEAVE() ((void)0)/'
    's/    znr_port_reboot\(\);\n    return false;/    return false;/'
    's/    znr_port_reboot\(\);\n    return false;/    znr_port_reboot();\n    return true;/'
    's/#define SWAP_LEAVE\(\) znr_adm_settings_leave\(\)/#define SWAP_LEAVE() ((void)0)/'
  )
  cp "$work/lk_region.inc" "$work/lk_region.orig"
  for m in "${!region_edits[@]}"; do
    n=$((${#mutant_label[@]} + m + 1))
    perl -0pi -e "${region_edits[m]}" "$work/lk_region.inc"
    if cmp -s "$work/lk_region.inc" "$work/lk_region.orig"; then
      echo "FAIL mutant ${region_labels[m]} did not apply"
      status=1
    elif ! "$cc" "${cflags[@]}" -Wno-unused-function -DZNR_RADIO_LIFECYCLE=1 -I "$work" "${inc[@]}" \
        -o "$work/region-mutant$m" "$here/settings_gate.c" "$work/admission-plain.o" \
        > "$work/region-mutant$m.build" 2>&1; then
      # A mutant that does not compile proves nothing: report it, do not count it caught.
      echo "FAIL mutant ${region_labels[m]} does not build"
      cat "$work/region-mutant$m.build"
      status=1
    elif "$work/region-mutant$m" > "$work/region-mutant$m.log" 2>&1; then
      echo "FAIL mutant ${region_labels[m]} was not caught"
      status=1
    else
      echo "ok   mutant $n caught: ${region_labels[m]}"
    fi
    cp "$work/lk_region.orig" "$work/lk_region.inc"
  done
fi

# N92 requirement 2: the pending copy of a join that saves (znet_saved_join.c), run as
# it is with recording fakes for the saved record. Then each planted defect in a copy
# of it must make the test fail. The last two are in the pending query (N93 follow-up).
sj_src=$src/znet_saved_join.c
if "$cc" "${cflags[@]}" "${inc[@]}" -c "$sj_src" -o "$work/saved-join.o" \
  && "$cc" "${cflags[@]}" "${inc[@]}" -c "$here/saved_join_test.c" -o "$work/saved-join-test.o" \
  && "$cc" -o "$work/saved-join-test" "$work/saved-join.o" "$work/saved-join-test.o" \
  && "$work/saved-join-test" > "$work/saved-join.log" 2>&1; then
  cat "$work/saved-join.log"
else
  cat "$work/saved-join.log" 2>/dev/null || true
  echo "FAIL saved join state machine"
  status=1
fi

if [ "${NO_MUTANTS:-0}" != 1 ] && [ "$status" -eq 0 ]; then
  sj_labels=('join_start_arms_without_arm' 'joining_settle_drops_copy'
    'uncertain_save_keeps_record' 'failed_join_stores' 'settle_ignores_trial'
    'drop_keeps_key' 'start_keeps_earlier_copy' 'unstaged_saved_stores'
    'unstaged_not_marked' 'unstaged_not_settled'
    'pending_ignores_unstaged' 'pending_always')
  sj_edits=(
    's/    if \(!arm\) \{\n        return;\n    \}/    if (0 \&\& !arm) {\n        return;\n    }/'
    's|case ZWN_T_JOINING:\n        return; // still pending|case ZWN_T_JOINING:\n        break; // still pending|'
    's|(case ZWN_T_NOT_SAVED:\n        // The save may have partly run: the record cannot be trusted\.\n        )ops->forget\(\);|$1(void)0;|'
    's|    case ZWN_T_SAVED:\n|    case ZWN_T_FAILED:\n    case ZWN_T_SAVED:\n|'
    's#if \(!have \|\| n != p->n\) \{#if (!have || (n != p->n \&\& 0)) {#'
    's|wipe\(p, sizeof \*p\);|wipe(p, sizeof p->armed);|'
    's|    znr_saved_join_drop\(p\);\n    if \(!arm|    if (!arm|'
    's|(// Saved with no copy to record[^\n]*\n\s*)ops->forget\(\);|$1ops->store(p->ssid, p->ssid_len, p->key, p->key_len);|'
    's|        p->unstaged = true;\n        p->n = n;|        p->n = n;|'
    's|if \(!p->armed && !p->unstaged\) \{|if (!p->armed) {|'
    's#    return p->armed \|\| p->unstaged;#    return p->armed;#'
    's#    return p->armed \|\| p->unstaged;#    (void)p;\n    return true;#'
  )
  sj_original=$work/original-saved-join.c
  cp "$sj_src" "$sj_original"
  for m in "${!sj_edits[@]}"; do
    n=$((${#mutant_label[@]} + ${#region_labels[@]} + m + 1))
    perl -0pi -e "${sj_edits[m]}" "$sj_src"
    if cmp -s "$sj_src" "$sj_original"; then
      echo "FAIL mutant ${sj_labels[m]} did not apply"
      status=1
    elif ! "$cc" "${cflags[@]}" "${inc[@]}" -c "$sj_src" -o "$work/sj-mutant.o" > "$work/sj-mutant.build" 2>&1 \
      || ! "$cc" -o "$work/sj-mutant" "$work/sj-mutant.o" "$work/saved-join-test.o" > "$work/sj-mutant.build" 2>&1; then
      echo "FAIL mutant ${sj_labels[m]} does not build"
      cat "$work/sj-mutant.build"
      status=1
    elif "$work/sj-mutant" > "$work/sj-mutant.log" 2>&1; then
      echo "FAIL mutant ${sj_labels[m]} was not caught"
      status=1
    else
      echo "ok   mutant $n caught: ${sj_labels[m]}"
    fi
    cp "$sj_original" "$sj_src"
  done
fi

if [ "$status" -eq 0 ]; then
  echo "radio admission host tests: ok"
fi
exit "$status"
