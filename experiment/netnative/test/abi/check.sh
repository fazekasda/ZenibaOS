#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Compile the layout probes as C11, C++11 and Rust, for the host and the
# soft-float Cortex-M33, and require the same .zn_layout bytes from all six.
#
#   nix develop -c bash experiment/netnative/test/abi/check.sh
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../../../.."
probes=experiment/netnative/test/abi
min_bytes=40 # The first ten words. Later records append to them.

out=$(mktemp -d)
trap 'rm -rf "$out"' EXIT

fail() {
  echo "abi layout: FAIL: $*" >&2
  exit 1
}

warn=(-Wall -Wextra -Werror -pedantic -I firmware/net)
rust=(--edition 2024 --crate-type=lib --emit=obj -D warnings)
m33=(-mcpu=cortex-m33 -mthumb -mfloat-abi=soft)

"${CC:-cc}" -std=c11 "${warn[@]}" -c "$probes/layout.c" -o "$out/host-c.o"
"${CXX:-c++}" -std=c++11 "${warn[@]}" -x c++ -c "$probes/layout.c" -o "$out/host-cxx.o"
rustc "${rust[@]}" "$probes/layout.rs" -o "$out/host-rust.o"
arm-none-eabi-gcc "${m33[@]}" -std=c11 "${warn[@]}" -c "$probes/layout.c" -o "$out/arm-c.o"
arm-none-eabi-g++ "${m33[@]}" -std=c++11 "${warn[@]}" -x c++ -c "$probes/layout.c" -o "$out/arm-cxx.o"
rustc "${rust[@]}" --target thumbv8m.main-none-eabi "$probes/layout.rs" -o "$out/arm-rust.o"

# host-rust comes first because the others are compared with it.
for name in host-rust host-c host-cxx arm-rust arm-c arm-cxx; do
  objcopy=objcopy
  [[ $name == arm-* ]] && objcopy=arm-none-eabi-objcopy
  bin=$out/$name.bin
  "$objcopy" -O binary -j .zn_layout "$out/$name.o" "$bin"
  # A missing section gives an empty or absent file, and two of those compare equal.
  [[ -s $bin ]] || fail "$name has no .zn_layout"
  size=$(stat -c %s "$bin")
  ((size >= min_bytes && size % 4 == 0)) || fail "$name .zn_layout is $size bytes"
  cmp "$out/host-rust.bin" "$bin" || fail "$name differs from host-rust"
done

echo "abi layout: ok, 6 sections of $size bytes match"
