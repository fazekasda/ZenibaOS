#!/usr/bin/env bash
# N26: build and run the scan binding host tests.
#
# usage: run.sh <repo root> <work directory>
#
# 1. scan_rules.rs with an unchanged copy of firmware/src/net/scan.rs as a
#    static library (rustc on PATH).
# 2. harness.c with firmware/net/scan_service.c, the real N25 scan.c and the
#    SET05 scripted driver, with ASan and UBSan and plain at -O2.
# 3. diff.py: the V1 Scanner (experiment/network-service/zeniba_wifiscan.py)
#    over the SET05 table against the binding over scan.c, 8 seeds (python3
#    on PATH).
# 4. With ARM_CC set: scan_service.c for the Cortex-M33, soft-float, and its
#    references: only the scan table and memset.
# 5. Planted defects in copies of scan_service.c and scan.rs; the named case
#    must fail each.
# Writes only below the work directory.
set -euo pipefail

root=$1
work=$2
here=$root/experiment/netnative/test/scan_service
net=$root/firmware/net
stub=$root/experiment/network-service/test/scan_stub
set05=$root/experiment/network-service
cc=${CC:-cc}
san=(-fsanitize=address,undefined -fno-sanitize-recover=all)
common=(-std=c11 -Wall -Wextra -Werror)
inc=(-I "$here/include" -I "$here" -I "$stub" -I "$net")
mkdir -p "$work"
status=0

rules() { # output dir, scan.rs
  mkdir -p "$1"
  cp "$here/scan_rules.rs" "$1/"
  cp "$2" "$1/scan.rs"
  chmod u+w "$1/"*
  rustc --edition 2024 --crate-type staticlib -C panic=abort -O \
    -o "$1/librules.a" "$1/scan_rules.rs"
}

build() { # output, scan_service.c, rules lib, extra flags...
  local out=$1 svc=$2 lib=$3; shift 3
  "$cc" "${common[@]}" "$@" "${inc[@]}" -o "$out" \
    "$here/harness.c" "$here/drv.c" "$svc" "$net/scan.c" "$lib" -lpthread -ldl
}

rules "$work/rules" "$root/firmware/src/net/scan.rs"
echo "ok   rules library from scan.rs"

build "$work/sanitized" "$net/scan_service.c" "$work/rules/librules.a" -O1 -g "${san[@]}"
if "$work/sanitized"; then echo "ok   build sanitized (status 0)"; else echo "FAIL build sanitized"; status=1; fi
build "$work/plain" "$net/scan_service.c" "$work/rules/librules.a" -O2
if "$work/plain" > "$work/plain.log" 2>&1; then
  echo "ok   build plain (status 0)"
else
  cat "$work/plain.log"; echo "FAIL build plain"; status=1
fi

"$cc" -shared -fPIC -O1 -std=c11 -I "$here" -I "$stub" -I "$set05/c" -o "$work/v1.so" \
  "$here/drv.c" "$set05/c/zeniba_scan.c"
"$cc" -shared -fPIC -O1 -std=c11 "${inc[@]}" -o "$work/n26.so" \
  "$here/drv.c" "$here/glue.c" "$net/scan_service.c" "$net/scan.c" \
  "$work/rules/librules.a" -lpthread -ldl
diffs=0
for seed in 1 2 3 4 5 6 7 8; do
  if python3 -I "$here/diff.py" "$work/v1.so" "$work/n26.so" "$set05" "$seed" 250; then
    diffs=$((diffs + 1))
  fi
done
if [ "$diffs" -eq 8 ]; then
  echo "ok   differential against V1 Scanner: 8 seeds"
else
  echo "FAIL differential against V1 Scanner: $diffs of 8 seeds passed"; status=1
fi

if [ -n "${ARM_CC:-}" ]; then
  if "$ARM_CC" -std=gnu11 -Wall -Wextra -Werror -Os -mcpu=cortex-m33 -mthumb -mfloat-abi=soft \
       -I "$net" -c -o "$work/svc-arm.o" "$net/scan_service.c"; then
    echo "ok   build arm (cortex-m33, soft-float)"
    undef=$("${ARM_NM:-arm-none-eabi-nm}" -u "$work/svc-arm.o" | awk '{print $2}' | sort | tr '\n' ' ')
    if [ "$undef" = "memset zn_scan_active zn_scan_cancel zn_scan_poll zn_scan_reset zn_scan_start " ]; then
      echo "ok   arm references: $undef"
    else
      echo "FAIL arm references: $undef"; status=1
    fi
  else
    echo "FAIL build arm"; status=1
  fi
fi

# Each mutant: file (svc or rules), the first case that must catch it, the
# text and its replacement.
mutants=(
  "svc|calls before init|    if (P == NULL) {|    if (0) {"
  "svc|closed from a stop to the next start|    if (P == NULL) {|    if (!ready()) {"
  "svc|closed from a stop to the next start|\\&available, false,|\\&available, available,"
  "svc|closed from a stop to the next start|    memset(\\&stats, 0, sizeof stats);|    memset(\\&stats, 0, sizeof stats); zn_scansvc_open();"
  "svc|calls before init|    if (!ready()) {\\n        stats.refused++;|    if (0) {\\n        stats.refused++;"
  "svc|calls before init|        return ZN_SCANSVC_BUSY;|        return 0;"
  "svc|calls before init|void zn_scansvc_step(uint32_t now_ms) {\\n    if (!ready()) {|void zn_scansvc_step(uint32_t now_ms) {\\n    if (0) {"
  "svc|calls before init|    if (!ready()) {\\n        return ZN_SCANSVC_STALE;|    if (0) {\\n        return ZN_SCANSVC_STALE;"
  "svc|calls before init|void zn_scansvc_cancel(uint32_t reader, uint32_t now_ms) {\\n    if (!ready()) {|void zn_scansvc_cancel(uint32_t reader, uint32_t now_ms) {\\n    if (0) {"
  "svc|reset ends readers and restores|        zn_scan_reset(now_ms);\\n|\\n"
  "svc|activate and restore|        (void)P->set_active(P->ctx, 0);|"
  "svc|activate and restore|        P->notify(P->ctx, fx->notify\\[i\\]);|"
  "svc|refusals touch no radio|    if (passive) {|    if (0) {"
  "svc|cancel drains and late data|zn_scan_active(now_ms), \\&r);|0, \\&r);"
  "svc|timeout and loss reach every reader|    if (rc == ZN_SCAN_RUNNING) {|    if (rc != ZN_SCAN_DONE) {"
  "rules|join or epoch change keeps station|st.status == 0 \\&\\& st.epoch == epoch|st.status == 0"
  "rules|refusals touch no radio|        if st.joining() {|        if false {"
  "rules|compatible readers share one scan|Phys::Running { table, .. } if !others =>|Phys::Running { table, .. } =>"
  "rules|four failures recover without cancel|Slot::Failed(..)) {\\n                \\*s = Slot::Free;|Slot::Free) {\\n                *s = Slot::Free;"
  "rules|joining or ap refuses sharing|        // The design rejects every request|        if let Phys::Running { kind: k, .. } = self.phys { if k == kind { if let Some(i) = self.free_slot() { return Ok(Accepted::Joined(self.issue(i))); } } }\n        // The design rejects every request"
  "rules|reset ends readers and restores|                fx.notify(t);\\n            }\\n            \\*s = Slot::Free;|            }\\n            *s = Slot::Free;"
)
m=0
for row in "${mutants[@]}"; do
  m=$((m + 1))
  IFS='|' read -r kind expect from to <<< "$row"
  d=$work/mutant$m
  mkdir -p "$d"
  if [ "$kind" = svc ]; then orig=$net/scan_service.c; else orig=$root/firmware/src/net/scan.rs; fi
  sed -z "s|$from|$to|" "$orig" > "$d/src"
  if cmp -s "$orig" "$d/src"; then
    echo "FAIL mutant $m did not apply"; status=1; continue
  fi
  if [ "$kind" = svc ]; then
    cp "$d/src" "$d/scan_service.c"
    lib=$work/rules/librules.a; svc=$d/scan_service.c
  else
    rules "$d" "$d/src" 2> "$d/rustc.log"
    lib=$d/librules.a; svc=$net/scan_service.c
  fi
  build "$d/run" "$svc" "$lib" -O1 -Wno-unused-function -Wno-unused-variable -Wno-unused-parameter
  if "$d/run" > "$d.log" 2>&1; then
    cat "$d.log"; echo "FAIL mutant $m was not caught"; status=1
  else
    caught=$(grep -m1 "^FAIL " "$d.log" || true)
    if [[ "$caught" == "FAIL $expect:"* ]]; then
      echo "ok   mutant $m caught by: $expect"
    else
      cat "$d.log"; echo "FAIL mutant $m failed elsewhere: $caught"; status=1
    fi
  fi
done

if [ "$status" -eq 0 ]; then
  echo "scan service harness: ok"
fi
exit "$status"
