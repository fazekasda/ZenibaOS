#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
#   run.sh <zeniba_stack_guard.c> <work dir>
#
# Runs the stack guard of the native images on QEMU's Cortex-M33 (mps2-an505), whose
# exception entry follows the architecture's stack limit rules. Needs
# arm-none-eabi-gcc and qemu-system-arm. Then plants defects in a copy of the
# guard, and each must fail the case named for it.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
guard=$(realpath "$1")
work=$2
mkdir -p "$work"
work=$(cd "$work" && pwd)
names=(- push frame masked entry handler floats core1 other headroom ends route)

# one <guard.c> <case number>: prints ok, or what failed
one() {
  arm-none-eabi-gcc -mcpu=cortex-m33 -mthumb -mfloat-abi=softfp -std=gnu11 -Os \
    -Wall -Wextra -Werror -ffreestanding -nostdlib -DCASE="$2" -DGUARD="\"$1\"" \
    -DZSG_CPUID=fake_cpuid -I"$here/hw" -I"$(dirname "$guard")" -T "$here/link.ld" -Wl,--build-id=none,--no-warn-rwx-segments \
    "$here/test_guard.c" "$here/guard.c" -o "$work/case.elf" || return 2
  timeout 20 qemu-system-arm -M mps2-an505 -nographic -monitor none -serial none \
    -semihosting-config enable=on,target=native -kernel "$work/case.elf" > "$work/case.log" 2>&1 || true
  if grep -q 'Lockup' "$work/case.log"; then
    echo lockup
  else
    head -n 1 "$work/case.log"
  fi
}

expected() {
  case ${names[$1]} in core1 | other) echo lockup ;; *) echo ok ;; esac
}

for i in 1 2 3 4 5 6 7 8 9 10 11; do
  got=$(one "$guard" "$i")
  [ "$got" = "$(expected "$i")" ] || { echo "FAIL ${names[$i]}: $got"; exit 1; }
  echo "ok   ${names[$i]}"
done

# mutant <name> <case number> <sed expression>
mutant() {
  sed -E "$3" "$guard" > "$work/mutant.c"
  if cmp -s "$guard" "$work/mutant.c"; then
    echo "FAIL mutant $1 changed nothing"
    exit 1
  fi
  got=$(one "$work/mutant.c" "$2")
  [ "$got" != "$(expected "$2")" ] || { echo "FAIL mutant $1 passed case ${names[$2]}"; exit 1; }
  echo "ok   mutant $1 caught by ${names[$2]}: ${got#FAIL }"
}
mutant no-limit 1 's/^    __asm volatile \("msr msplim, %0".*$//'
mutant stale-stack 1 '/"msr msp, r2\\n"/d'
mutant limit-kept 1 '/"msr msplim, r2\\n"/d'
mutant no-core-test 7 '/"cbnz r2, 1f\\n"/d'
mutant no-cause-test 8 '/"bpl 1f\\n"/d'
mutant always-exact 1 's/if \(sp > limit && /if (sp >= limit \&\& /'
mutant no-check-word 1 's/ && record == record_of\(address\)//'
mutant any-reason 1 's/if \(\(watchdog_hw->reason .*$/if (true) {/'
mutant nothing-ended 10 's/^    zsg_before_reset\(\);$//'
mutant other-stops 11 's/"1: b\.w zsg_other_fault\\n"/"1: bkpt #0\\n"/'
echo "stack guard: ok"
