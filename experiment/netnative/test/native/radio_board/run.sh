#!/usr/bin/env bash
# N87: the production board ports (firmware/runtime/znet_radio_board.c) under the
# production radio service adapter (N86) and the production radio rules (the N84
# FFI, built with --cfg zeniba_radio_ffi). The driver seams are fakes in
# board_test.c. Each scenario runs in its own process. Then each mutant below is
# planted in a copy of the board port and must make at least one scenario fail.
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
  open_hotspot protected_hotspot protected_fail_closed protected_mode_mismatch
  dhcp_failure_closed station_join_async station_not_found saved_selection_restore
  saved_selection_missing refused_join_drained late_join_answer_discarded
  stop_ap_sticky_reboots stop_ap_clean_no_reboot wrong_core_no_hardware
  configure_caps_clients publish_keeps_renumber_signal board_start_refused_before_init
)

# Each mutant: a label, and a perl substitution on the board port copy. Each
# must make at least one scenario fail.
mutant_label=(
  'protected_mode_unchecked'
  'refusal_not_drained'
  'saved_selection_uses_target'
  'dhcp_failure_ignored'
  'presence_from_logical_active'
  'publish_consumes_station'
  'board_start_without_ready_guard'
)
mutant_edit=(
  's/if \(B\.ap\.protected_mode != want_protected\) \{/if (0) {/'
  's/drain_refusal\(\);/(void)drain_refusal;/g'
  's/        cfg\.ssid = saved\.ssid;/        cfg.ssid = t->ssid;/'
  's/    if \(dhcp != 0\) \{/    if (0) {/'
  's/ev\.flag = stop_rc == ZN_AP_OK \? 1 : 0;/ev.flag = ((void)stop_rc, zn_ap_observe(\&B.ap, NULL) ? 0 : 1);/; s/        ev\.ap = zn_ap_stop\(&B\.ap\) != ZN_AP_OK \? 1 : 0;/        (void)zn_ap_stop(\&B.ap);\n        ev.ap = zn_ap_observe(\&B.ap, NULL) ? 1 : 0;/'
  's/zn_station_snapshot\(&B\.station, snapshot\);/(void)zn_station_observe(\&B.station, snapshot);/'
  's/    if \(!zrb_ready\(\)\) \{/    if (0) {/'
)

# The board port's includes are relative to firmware/runtime and firmware/net,
# so the tree is a copy of the directories it reads, laid out as in the repository.
tree=$work/tree
rm -rf "$tree"
mkdir -p "$tree/firmware/net" "$tree/firmware/runtime" "$tree/firmware/src"
cp --no-preserve=mode "$root"/firmware/net/*.h "$tree/firmware/net/"
cp -R --no-preserve=mode "$root/firmware/src/net" "$tree/firmware/src/net"
cp --no-preserve=mode "$root/firmware/runtime/znet_radio.h" "$root/firmware/runtime/znet_radio_service.h" \
  "$root/firmware/runtime/znet_radio_service.c" "$root/firmware/runtime/znet_radio_board.h" \
  "$root/firmware/runtime/znet_radio_board.c" "$root/firmware/runtime/znet_radio_admission.c" \
  "$root/firmware/runtime/znet_radio_admission.h" "$root/firmware/runtime/zeniba_wifi_native.h" \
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

# Builds the test program: the board port at $1 and the adapter, against the
# rules library $2. The adapter's own stub of py/obj.h comes from the N86 test.
build_test() {
  local board=$1 lib=$2 exe=$3
  "$cc" "${cflags[@]}" -I "$here/stub" -I "$here/../radio_service/stub" \
    -I "$tree/firmware/net" -I "$tree/firmware/runtime" \
    -o "$exe" "$here/board_test.c" "$board" \
    "$tree/firmware/runtime/znet_radio_service.c" "$tree/firmware/runtime/znet_radio_admission.c" \
    "$lib" -lpthread -ldl -lm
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
build_test "$tree/firmware/runtime/znet_radio_board.c" "$work/clean/libradio_ffi.a" "$work/board"
echo "ok   board port, adapter and test built with -Wall -Wextra -Werror -pedantic"

if run_all "$work/board"; then
  echo "ok   all ${#scenarios[@]} scenarios pass against the production board port"
else
  echo "FAIL scenarios against the production board port"
  status=1
fi

if [ "${NO_MUTANTS:-0}" != 1 ] && [ "$status" -eq 0 ]; then
  board=$tree/firmware/runtime/znet_radio_board.c
  original=$work/board-original.c
  cp "$board" "$original"
  for m in "${!mutant_edit[@]}"; do
    cp "$original" "$board"
    perl -0pi -e "${mutant_edit[m]}" "$board"
    if cmp -s "$board" "$original"; then
      echo "FAIL mutant ${mutant_label[m]} did not apply"
      status=1
      continue
    fi
    if ! build_test "$board" "$work/clean/libradio_ffi.a" "$work/mutant$m"; then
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
  cp "$original" "$board"
fi

if [ "$status" -eq 0 ]; then
  echo "radio board port host tests: ok"
fi
exit "$status"
