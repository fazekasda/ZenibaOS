#!/usr/bin/env bash
# N59: build and run the WLAN binding host test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree> <work directory>
#
# Needs rustc, make, perl and a C compiler on PATH. Builds one static library
# from radio_bridge.rs (the N52 test service over the real claim.rs, mode.rs
# and scan.rs, unchanged) and scan_rules.rs (the N26 rules over an unchanged
# scan.rs), builds the pinned MicroPython unix port with znet_wlan.c,
# znet_radio.c, modznet.c, zeniba_ops.c, the real scan.c and scan_service.c
# and the _znrtest and _znwtest bindings (variant zeniba-netwlan,
# AddressSanitizer and UBSan), and runs test_wlan.py on it. Then plants each
# mutant below in place in the stable runtime copy, rebuilds only what
# changed, restores the original and requires the named case to fail it.
# Writes only below the work directory.
set -euo pipefail

root=$1
mpy=$2
work=$3
here=$(cd "$(dirname "$0")" && pwd)
test=$root/experiment/netnative/test
rs=$root/firmware/src/net
runtime=$root/firmware/runtime
net=$root/firmware/net
variant=zeniba-netwlan
jobs=${JOBS:-4}

# Each mutant: the file, the case that must catch it, then a perl
# substitution on the copy. A reader a reset
# leaves behind surfaces in the next case, after the clean() that resets the
# fake world, so the reset mutant names that case.
mutants=(
  'znet_wlan.c|authority_each_setter|s/if \(!znr_holder\(grant\) \|\| grant->slot != slot \|\| grant->generation != generation\) \{/if (!znr_holder(grant)) {/'
  'znet_wlan.c|authority_each_setter|s/grant->slot != slot \|\| grant->generation != generation/grant->generation != generation/'
  'znet_wlan.c|stale_and_foreign_grants|s/\|\| grant->generation != generation\) \{/) {/'
  'znet_wlan.c|sta_active_connect_disconnect|s/    if \(!mp_obj_is_true\(args\[1\]\)\) \{\n        return off_if_mine/    if (0) {\n        return off_if_mine/'
  'znet_wlan.c|key_rules|s/if \(n < ZNR_KEY_MIN \|\| n > ZNR_KEY_MAX\) \{\n        mp_raise_ValueError\(MP_ERROR_TEXT\("key 8/if (n > ZNR_KEY_MAX) {\n        mp_raise_ValueError(MP_ERROR_TEXT("key 8/'
  'znet_wlan.c|key_rules|s/    if \(security == ZNW_SEC_OPEN\) \{\n        if \(has_key\) \{/    if (security == ZNW_SEC_OPEN) {\n        if (0) {/'
  'znet_wlan.c|redaction|s/    wipe_key\(t->key, sizeof\(t->key\), key_len, counted\);/    (void)key_len;/'
  'znet_wlan.c|redaction|s/    wipe_key\(c->key, sizeof\(c->key\), c->has_key \? c->key_len : 0, counted\);/    (void)counted;/'
  'znet_wlan.c|staged_claim_isolation|s/staged\.sequence != g->sequence\)\) \{/0)) {/'
  'znet_wlan.c|owner_stop_and_reset|s/    if \(staged\.valid && staged\.slot == slot\) \{\n        clear_staged\(\);/    if (0) {\n        clear_staged();/'
  'znet_wlan.c|scan_ownership|s/    if \(slot < ZO_SLOTS\) \{\n        cancel_reader\(slot\);/    if (0) {\n        cancel_reader(slot);/'
  'znet_wlan.c|scan_filters_and_arguments|s/        cancel_reader\(s\);\n    \}\n    clear_staged\(\);/        (void)s;\n    }\n    clear_staged();/'
  'znet_wlan.c|scan_ownership|s/bool stale = used && readers\[slot\]\.generation != generation;/bool stale = false;/'
  'znet_wlan.c|scan_pending_and_results|s/    if \(scan_begin\(slot, generation, &reader\)\) \{\n        mp_raise_OSError\(MP_EAGAIN\);/    if (0) {\n        mp_raise_OSError(MP_EAGAIN);/'
  'znet_wlan.c|scan_pending_and_results|s/r\.security == 0 \? ZNW_SEC_OPEN : ZNW_SEC_UNKNOWN/ZNW_SEC_OPEN/'
  'znet_wlan.c|scan_pending_and_results|s/r\.hidden != 0/0/'
  'znet_wlan.c|scan_pending_and_results|s/    \/\/ The list is built: now the caller.s scan ends.\n    cancel_reader\(slot\);/    ;/'
  'znet_wlan.c|scan_cancel_and_errors|s/        case ZN_SCANSVC_TIMEOUT:\n            mp_raise_OSError\(MP_ETIMEDOUT\);/        case ZN_SCANSVC_TIMEOUT:\n            mp_raise_OSError(MP_EIO);/'
  'znet_wlan.c|sta_active_connect_disconnect|s/return s->cause == ZN_LINK_CAUSE_AUTH \? ZNW_STAT_WRONG_PASSWORD/return s->cause == ZN_LINK_CAUSE_NOT_FOUND ? ZNW_STAT_WRONG_PASSWORD/'
  'znet_wlan.c|ifconfig_ipconfig|s/\(inv & \(inv \+ 1u\)\) != 0/(inv \& (inv + 1u)) == 99/'
  'znet_wlan.c|ap_staging|s/\*security = mp_obj_get_int\(v\);\n            c->has_security = 1;/*security = mp_obj_get_int(v);\n            c->has_security = 0;/'
  'znet_wlan.c|authority_each_setter|s/            const znr_service_t \*svc = need_authority\(&g, &ctx\);\n            uint8_t macs/            const znr_service_t *svc = znr_service(&ctx); (void)memset(&g, 0, sizeof g); if (!znr_holder(&g)) { mp_raise_OSError(MP_EPERM); }\n            uint8_t macs/'
  'znet_wlan.c|staged_claim_isolation|s/\n        && staged\.slot == slot && staged\.generation == generation && staged\.sequence == g\.sequence;/;/'
  'znet_radio.c|stale_and_foreign_grants|s/\*out = latest;\n/memset(out, 0, sizeof(*out));\n/'
  'scan.rs|scan_pending_and_results|s/fx\.deactivate = true;/fx.deactivate = false;/'
)

mkdir -p "$work"

rules() { # output dir, directory with the Rust sources, bridge file
  rm -rf "$1"
  mkdir -p "$1/net" "$1/rules"
  cp "${3:-$test/native/radio/radio_bridge.rs}" "$1/wlan_bridge.rs"
  chmod u+w "$1/wlan_bridge.rs"
  printf '\n#[path = "rules/scan_rules.rs"]\nmod scan_rules;\n' >> "$1/wlan_bridge.rs"
  cp "$test/scan_service/scan_rules.rs" "$1/rules/"
  cp "$2/scan.rs" "$1/rules/"
  for f in abi claim handles mode scan station; do cp "$2/$f.rs" "$1/net/"; done
  chmod -R u+w "$1"
  rustc --edition 2024 --crate-type staticlib -C panic=abort -O \
    -o "$1/libwlan.a" "$1/wlan_bridge.rs"
}
rules "$work/rules" "$rs"
echo "ok   bridge library from claim.rs, mode.rs and scan.rs"

if [ ! -d "$work/mp" ]; then
  cp -R --no-preserve=mode "$mpy" "$work/mp"
fi
mkdir -p "$work/mp/ports/unix/variants/$variant"
cp -R "$here/unix-variant/." "$work/mp/ports/unix/variants/$variant/"

build() { # runtime directory, bridge library
  # Delete qstr.i.last so make preprocesses all sources; the incremental
  # one-source path trips makeqstrdefs.py when a header comes first.
  rm -f "$work/mp/ports/unix/build-$variant/genhdr/qstr.i.last"
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant \
    USER_C_MODULES="$here/usermod" ZENIBA_WLAN_LIB="$2" \
    ZENIBA_RUNTIME_DIR="$1" >> "$work/build-log" 2>&1 || { cat "$work/build-log"; return 1; }
}
exe=$work/mp/ports/unix/build-$variant/micropython
runtime_copy() { # stable directory; other files stay for incremental builds
  mkdir -p "$1"
  cp -f "$runtime"/znet_radio.[ch] "$runtime"/znet_wlan.[ch] "$runtime"/modznet.[ch] "$runtime"/zeniba_ops.[ch] \
    "$runtime"/zeniba_net_ops.[ch] "$runtime"/zeniba_ipc_py.h "$runtime"/zeniba_op_open.h "$1/"
  cp -f "$net/net_abi.h" "$net/scan.h" "$net/scan_service.h" "$1/"
  chmod -R u+w "$1"
}
restore_runtime() { # file name
  cp -f "$runtime/$1" "$work/runtime/$1"
}
verify_runtime() {
  local f
  for f in znet_radio.c znet_radio.h znet_wlan.c znet_wlan.h modznet.c modznet.h \
    zeniba_ops.c zeniba_ops.h zeniba_net_ops.c zeniba_net_ops.h \
    zeniba_ipc_py.h zeniba_op_open.h; do
    cmp -s "$runtime/$f" "$work/runtime/$f" || { echo "FAIL runtime $f differs from the original"; status=1; }
  done
  for f in net_abi.h scan.h scan_service.h; do
    cmp -s "$net/$f" "$work/runtime/$f" || { echo "FAIL runtime $f differs from the original"; status=1; }
  done
}

status=0
runtime_copy "$work/runtime"
build "$work/runtime" "$work/rules/libwlan.a"
echo "ok   unix port built"

run_test() { # output file
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 600 "$exe" "$here/test_wlan.py" > "$1" 2>&1
}
rc=0
run_test "$work/test-log" || rc=$?
cat "$work/test-log"
if [ "$rc" -ne 0 ]; then echo "FAIL test run (exit $rc)"; exit 1; fi
echo "ok   test run (status 0)"

for m in $(seq 1 "${#mutants[@]}"); do
  IFS='|' read -r file expect edit <<< "${mutants[m-1]}"
  lib=$work/rules/libwlan.a
  if [ "$file" = scan.rs ]; then
    mkdir -p "$work/rs$m"
    cp "$rs"/*.rs "$work/rs$m/"
    chmod -R u+w "$work/rs$m"
    perl -0pi -e "$edit" "$work/rs$m/scan.rs"
    if cmp -s "$rs/scan.rs" "$work/rs$m/scan.rs"; then echo "FAIL mutant $m did not apply"; status=1; continue; fi
    rules "$work/rules$m" "$work/rs$m"
    lib=$work/rules$m/libwlan.a
    rm -f "$exe"
    if ! build "$work/runtime" "$lib"; then echo "FAIL mutant $m does not build"; status=1; continue; fi
  else
    # C mutants are planted in the ONE stable runtime directory in place,
    # rebuilt, run, and the original file is always restored afterwards.
    cp -f "$runtime/$file" "$work/runtime/$file"
    perl -0pi -e "$edit" "$work/runtime/$file"
    if cmp -s "$runtime/$file" "$work/runtime/$file"; then
      restore_runtime "$file"
      echo "FAIL mutant $m did not apply"
      status=1
      continue
    fi
    if ! build "$work/runtime" "$lib"; then
      restore_runtime "$file"
      echo "FAIL mutant $m does not build"
      status=1
      continue
    fi
  fi
  rc=0
  run_test "$work/mutant$m.log" || rc=$?
  if [ "$file" != scan.rs ]; then restore_runtime "$file"; fi
  if [ "$rc" -eq 0 ]; then
    echo "FAIL mutant $m was not caught"; status=1
  elif grep -q "^FAIL $expect\$" "$work/mutant$m.log"; then
    echo "ok   mutant $m caught by: $expect"
  else
    grep -A3 '^FAIL' "$work/mutant$m.log" || tail -n 20 "$work/mutant$m.log"
    echo "FAIL mutant $m failed elsewhere (exit $rc)"; status=1
  fi
done
verify_runtime

if [ "$status" -eq 0 ]; then
  echo "wlan binding host tests: ok"
fi
exit "$status"
