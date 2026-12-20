#!/usr/bin/env bash
# N60: build and run the guest resolver seam host test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree> <work directory>
#
# Stages a copy of firmware/runtime/zeniba_loader.c and applies
# experiment/netnative/patches/n60-guest-resolver.patch with --fuzz=0 (the
# patch is not applied to any image and zeniba_loader.c in the tree stays V1
# unchanged). Builds the pinned MicroPython unix port (variant
# zeniba-netguest, AddressSanitizer and UBSan) with the staged loader and
# znet_guest.c, the real N23 resolver over the scripted DNS client of
# zngtest.c, and znet_socket.c, znet_poll.c and znet_wlan.c for their real
# module globals. Runs test_guest_resolver.py, then plants each mutant below
# into the stable runtime copy in place, rebuilds, restores the original and
# requires the named case to fail it. Writes only below the work directory.
set -euo pipefail

root=$1
mpy=$2
work=$3
here=$(cd "$(dirname "$0")" && pwd)
runtime=$root/firmware/runtime
net=$root/firmware/net
patchfile=$root/experiment/netnative/patches/n60-guest-resolver.patch
variant=zeniba-netguest
jobs=${JOBS:-4}

# Each mutant: the case that must fail, the staged file, then a perl
# substitution on the copy. A blank change is an error.
mutants=(
  'standard_imports|znet_guest.c|s/if \(name_is\(name, "network"\)\) \{/if (0) {/'
  'standard_imports|znet_guest.c|s/if \(name_is\(name, "usocket"\)\) \{/if (0) {/'
  'package_shadowing|znet_guest.c|s/        return MP_OBJ_NULL;\n    \}\n    if \(name_is\(name, "socket"\)\)/        if (name_is(name, "socket")) { return get_managed_module(slot, ZNG_SOCKET); }\n        return MP_OBJ_NULL;\n    }\n    if (name_is(name, "socket"))/'
  'cache_isolation|znet_guest.c|s/return get_managed_module\(slot, ZNG_/return get_managed_module(0, ZNG_/g'
  'numeric_lookup|znet_guest.c|s/return address_list\(answer\.address, \(uint16_t\)port, af_inet, \(int\)type, \(int\)proto\);/return address_list(answer.address, (uint16_t)(port + 1), af_inet, (int)type, (int)proto);/'
  'named_lookup|znet_guest.c|s/zng_pending_t \*p = find_pending\(/zng_pending_t *p = NULL; (void)find_pending(/'
  'named_lookup|znet_guest.c|s/zn_resolver_take\(binding\.resolver, &p->id, p->operation, &answer\)/zn_resolver_take(binding.resolver, \&p->id, p->operation + 1, \&answer)/'
  'named_lookup|znet_guest.c|s/if \(status == ZN_STATUS_WOULD_BLOCK\) \{\n            mp_raise_OSError\(MP_EAGAIN\);\n        \}/if (status == ZN_STATUS_WOULD_BLOCK) {\n            mp_raise_OSError(MP_EIO);\n        }/'
  'named_lookup|znet_guest.c|s/        stats\.started\+\+;\n        mp_raise_OSError\(MP_EAGAIN\);/        stats.started++;\n        mp_raise_OSError(MP_EIO);/'
  'named_lookup|znet_guest.c|s/p->used = false;\n        stats\.resolved\+\+;/p->used = true;\n        stats.resolved++;/'
  'teardown_cancels|znet_guest.c|s/    if \(slot >= ZL_SLOTS\) \{\n        return;\n    \}\n    cancel_slot\(slot\);/    if (slot >= ZL_SLOTS) {\n        return;\n    }\n    (void)slot;/'
  'reset_cancels|znet_guest.c|s/for \(uint8_t slot = 0; slot < ZL_SLOTS; \+\+slot\) \{\n        cancel_slot\(slot\);\n        for \(unsigned kind/for (uint8_t slot = 0; slot < ZL_SLOTS; ++slot) {\n        (void)slot;\n        for (unsigned kind/'
  'worker_lookup|znet_guest.c|s/find_pending\(\(uint8_t\)slot, host/find_pending((uint8_t)0, host/'
  'rebind_cancels|znet_guest.c|s/    for \(uint8_t slot = 0; slot < ZL_SLOTS; \+\+slot\) \{\n        cancel_slot\(slot\);\n    \}\n    if \(b == NULL\)/    if (0) {\n    }\n    if (b == NULL)/'
  'lookup_errors|znet_guest.c|s/if \(family == af_inet6\) \{\n        mp_raise_OSError\(MP_EAFNOSUPPORT\);/if (family == af_inet6) {\n        mp_raise_OSError(MP_EINVAL);/'
)

mkdir -p "$work"

# Stage a copy of the V1 loader and apply the netnative-owned seam patch. The
# patch also creates znet_guest.c and znet_guest.h in the staged copy only.
overlay="$work/overlay"
rm -rf "$overlay"
mkdir -p "$overlay/firmware/runtime"
cp "$runtime/zeniba_loader.c" "$runtime/zeniba_loader.h" "$overlay/firmware/runtime/"
patch -s -p1 --fuzz=0 --no-backup-if-mismatch -d "$overlay" < "$patchfile"
grep -q 'zng_guest_builtin(slot, level, false)' "$overlay/firmware/runtime/zeniba_loader.c"
grep -q 'zng_guest_builtin(slot, level, true)' "$overlay/firmware/runtime/zeniba_loader.c"
grep -q 'zng_guest_reset();' "$overlay/firmware/runtime/zeniba_loader.c"
grep -q 'zng_guest_forget(slot);' "$overlay/firmware/runtime/zeniba_loader.c"
test -s "$overlay/firmware/runtime/znet_guest.c"
test -s "$overlay/firmware/runtime/znet_guest.h"
echo "ok   loader staged with the guest resolver patch"

if [ ! -d "$work/mp" ]; then
  cp -R --no-preserve=mode "$mpy" "$work/mp"
fi
mkdir -p "$work/mp/ports/unix/variants/$variant"
cp -R "$here/unix-variant/." "$work/mp/ports/unix/variants/$variant/"
mkdir -p "$work/fs"

build() { # runtime directory
  # Delete qstr.i.last so make preprocesses all sources; the incremental
  # one-source path trips makeqstrdefs.py when a header comes first.
  rm -f "$work/mp/ports/unix/build-$variant/genhdr/qstr.i.last"
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant \
    USER_C_MODULES="$here/usermod" ZENIBA_RUNTIME_DIR="$1" >> "$work/build-log" 2>&1 || { cat "$work/build-log"; return 1; }
}
exe=$work/mp/ports/unix/build-$variant/micropython
runtime_copy() { # stable directory; other files stay for incremental builds
  mkdir -p "$1"
  cp -f "$overlay/firmware/runtime"/zeniba_loader.[ch] "$overlay/firmware/runtime"/znet_guest.[ch] "$1/"
  cp -f "$runtime"/znet_socket.[ch] "$runtime"/znet_poll.[ch] "$runtime"/znet_wlan.[ch] \
    "$runtime"/znet_radio.h "$runtime"/zeniba_ipc_py.h "$runtime"/zeniba_net_ops.h \
    "$runtime"/zeniba_ops.h "$runtime"/zeniba_op_open.h "$1/"
  cp -f "$net"/resolver.[ch] "$net"/net_abi.h "$net"/scan.h "$net"/scan_service.h "$1/"
  chmod -R u+w "$1"
}
restore_runtime() { # file name (mutants only touch the staged znet_guest.c)
  cp -f "$overlay/firmware/runtime/$1" "$work/runtime/$1"
}
verify_runtime() {
  local f
  for f in zeniba_loader.c zeniba_loader.h znet_guest.c znet_guest.h; do
    cmp -s "$overlay/firmware/runtime/$f" "$work/runtime/$f" || { echo "FAIL runtime $f differs from the original"; status=1; }
  done
  for f in znet_socket.c znet_socket.h znet_poll.c znet_poll.h znet_wlan.c znet_wlan.h \
    znet_radio.h zeniba_ipc_py.h zeniba_net_ops.h zeniba_ops.h zeniba_op_open.h; do
    cmp -s "$runtime/$f" "$work/runtime/$f" || { echo "FAIL runtime $f differs from the original"; status=1; }
  done
  for f in resolver.c resolver.h net_abi.h scan.h scan_service.h; do
    cmp -s "$net/$f" "$work/runtime/$f" || { echo "FAIL runtime $f differs from the original"; status=1; }
  done
}

status=0
runtime_copy "$work/runtime"
build "$work/runtime"
echo "ok   unix port built"

run_test() { # output file
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 600 "$exe" "$here/test_guest_resolver.py" "$work/fs" > "$1" 2>&1
}
rc=0
run_test "$work/test-log" || rc=$?
cat "$work/test-log"
if [ "$rc" -ne 0 ]; then echo "FAIL test run (exit $rc)"; exit 1; fi
echo "ok   test run (status 0)"

if [ -n "${NO_MUTANTS:-}" ]; then
  exit 0
fi

for m in $(seq 1 "${#mutants[@]}"); do
  IFS='|' read -r expect file edit <<< "${mutants[m-1]}"
  # Mutants are planted in the ONE stable runtime directory in place,
  # rebuilt, run, and the original file is always restored afterwards.
  cp -f "$overlay/firmware/runtime/$file" "$work/runtime/$file"
  perl -0pi -e "$edit" "$work/runtime/$file"
  if cmp -s "$overlay/firmware/runtime/$file" "$work/runtime/$file"; then
    restore_runtime "$file"
    echo "FAIL mutant $m did not apply"
    status=1
    continue
  fi
  if ! build "$work/runtime"; then
    restore_runtime "$file"
    echo "FAIL mutant $m does not build"
    status=1
    continue
  fi
  rc=0
  run_test "$work/mutant$m.log" || rc=$?
  restore_runtime "$file"
  if [ "$rc" -eq 0 ]; then
    echo "FAIL mutant $m was not caught"; status=1
  elif grep -q "^FAIL $expect:" "$work/mutant$m.log"; then
    echo "ok   mutant $m caught by: $expect"
  else
    grep -A3 '^FAIL' "$work/mutant$m.log" || tail -n 20 "$work/mutant$m.log"
    echo "FAIL mutant $m failed elsewhere (exit $rc)"; status=1
  fi
done
verify_runtime

if [ "$status" -eq 0 ]; then
  echo "guest resolver host tests: ok"
fi
exit "$status"
