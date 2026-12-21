#!/usr/bin/env bash
# N84: the production radio FFI (firmware/src/net, unchanged) as one Rust
# staticlib with a layout and constant harness, and smoke.c run against it. Then
# each mutant below is planted in a copy of the Rust sources and must fail the
# smoke test.
#
# usage: run.sh <repository root> <work directory>
#
# Needs rustc and a C compiler on PATH. Writes only below the work directory.
# NO_MUTANTS=1 runs the build and the smoke test only.
set -euo pipefail

root=$1
work=$2
here=$(cd "$(dirname "$0")" && pwd)
net=$root/firmware/src/net
cc=${CC:-cc}
mkdir -p "$work"

# Each mutant: the file under firmware/src/net, a label, and a perl
# substitution. Every one must make the smoke test fail.
mutant_file=(
  'ffi/radio.rs'
  'ffi/radio.rs'
  'ffi/radio.rs'
  'ffi/radio.rs'
  'radio.rs'
)
mutant_label=(
  'init_resets_sequence'
  'cause_not_checked'
  'constant_drift'
  'layout_drift'
  'vm_reset_same_epoch'
)
mutant_edit=(
  's/RADIO\.with\(\|r\| if r\.init\(vm_epoch\) \{ OK \} else \{ E_INVAL \}\)/RADIO.with(|r| { *r = Radio::new(vm_epoch); OK })/'
  's/cause: failure_cause\(e\.cause\)\?,/cause: e.cause,/g'
  's/pub const ACT_REBOOT: u8 = 8;/pub const ACT_REBOOT: u8 = 9;/'
  's/    pub station: u8,\n    pub ap: u8,/    pub ap: u8,\n    pub station: u8,/'
  's/if !self\.ready \|\| vm_epoch == self\.vm_epoch \{/if !self.ready {/'
)

# Builds the harness staticlib from the Rust sources in $1 into $2/libradio_ffi.a.
build_lib() {
  local src=$1 out=$2
  mkdir -p "$out"
  sed "s|@NET@|$src|g" "$here/harness.rs.in" > "$out/lib.rs"
  # --cfg zeniba_radio_ffi is the opt-in that exports the radio FFI; the native
  # image does not set it (see firmware/src/net/ffi/mod.rs).
  rustc --edition 2024 --crate-type staticlib -C panic=abort -O \
    --cfg zeniba_radio_ffi -o "$out/libradio_ffi.a" "$out/lib.rs"
}

# Builds smoke.c against the library $1 into $2.
build_smoke() {
  "$cc" -std=c11 -Wall -Wextra -Werror -pedantic \
    -I "$root/firmware/net" -o "$2" "$here/smoke.c" "$1"
}

status=0
rm -rf "$work/net"
cp -R --no-preserve=mode "$net" "$work/net"
chmod -R u+w "$work/net"

build_lib "$work/net" "$work/clean"
echo "ok   harness staticlib from the production radio FFI"
build_smoke "$work/clean/libradio_ffi.a" "$work/smoke"
if "$work/smoke" > "$work/smoke-log" 2>&1; then
  cat "$work/smoke-log"
  grep -qx 'ok   radio C ABI smoke test (all checks)' "$work/smoke-log"
  echo "ok   smoke test against the production sources"
else
  cat "$work/smoke-log"
  echo "FAIL smoke test against the production sources"
  status=1
fi

if [ "${NO_MUTANTS:-0}" != 1 ] && [ "$status" -eq 0 ]; then
  for m in "${!mutant_edit[@]}"; do
    file=$work/net/${mutant_file[m]}
    original=$work/original-$m
    cp "$file" "$original"
    perl -0pi -e "${mutant_edit[m]}" "$file"
    if cmp -s "$file" "$original"; then
      echo "FAIL mutant ${mutant_label[m]} did not change ${mutant_file[m]}"
      status=1
      cp "$original" "$file"
      continue
    fi
    build_lib "$work/net" "$work/mutant$m"
    build_smoke "$work/mutant$m/libradio_ffi.a" "$work/mutant$m/smoke"
    if "$work/mutant$m/smoke" > "$work/mutant$m/log" 2>&1; then
      echo "FAIL mutant ${mutant_label[m]} was not caught"
      status=1
    else
      echo "ok   mutant $((m + 1)) caught: ${mutant_label[m]}"
    fi
    cp "$original" "$file"
  done
fi

exit "$status"
