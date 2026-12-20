#!/usr/bin/env bash
# N58: build and run the poll host test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree> <work directory>
#
# Builds the pinned MicroPython unix port (variant zeniba-netpoll,
# AddressSanitizer and UBSan) with znet_poll.c, znet_socket.c and the _zstest
# model of the N57 fixture, runs test_poll.py, then plants each mutant below
# in place in the stable runtime copy, rebuilds, restores the original and
# requires the named case to fail it. Writes only below the work directory.
set -euo pipefail

root=$1
mpy=$2
work=$3
here=$(cd "$(dirname "$0")" && pwd)
runtime=$root/firmware/runtime
variant=zeniba-netpoll
jobs=${JOBS:-4}

# Each mutant: the case that must fail first, the file, then a sed expression
# on it. A blank expression target is an error: every mutant must apply.
mutants=(
  # the ioctl reports what the socket has, whatever the mask
  "object_results|znet_poll.c|s/return ready \& (requested | ALWAYS);/return ready;/"
  # ERR, HUP and NVAL are reported even when not asked: HUP dropped
  "masks|znet_poll.c|s/^#define ALWAYS (MP_STREAM_POLL_ERR | MP_STREAM_POLL_HUP | MP_STREAM_POLL_NVAL)/#define ALWAYS (MP_STREAM_POLL_ERR | MP_STREAM_POLL_NVAL)/"
  # positive and infinite waits are accepted
  "blocking_waits|znet_poll.c|s/if (n_args < 2 || args\[1\] == mp_const_none || mp_obj_get_int(args\[1\]) != 0) {/if (n_args >= 2 \&\& args[1] != mp_const_none \&\& mp_obj_get_int(args[1]) < 0) {/"
  # a refused wait is not counted
  "blocking_waits|znet_poll.c|s/^        COUNT(rejected);\$/        (void)0;/"
  # a pass that asks an idle object a second time
  "zero_time|znet_poll.c|s/^        flags\[i\] = (uint32_t)got;\$/        if (got == 0) { got = stream_p->ioctl(self->obj[i], MP_STREAM_POLL, self->events[i], \&errcode); } flags[i] = (uint32_t)got;/"
  # the pair names the flags first
  "object_results|znet_poll.c|s/mp_obj_t pair\[2\] = { self->obj\[i\], MP_OBJ_NEW_SMALL_INT(flags\[i\]) };/mp_obj_t pair[2] = { MP_OBJ_NEW_SMALL_INT(flags[i]), self->obj[i] };/"
  # an object without a flag is listed too
  "object_results|znet_poll.c|s/^        if (flags\[i\] != 0) {\$/        if (1) {/"
  # the default mask is POLLIN
  "blocking_waits|znet_poll.c|s/(MP_STREAM_POLL_RD | MP_STREAM_POLL_WR));\$/MP_STREAM_POLL_RD);/"
  # unregister leaves the masks behind
  "masks|znet_poll.c|s/^            self->events\[i\] = self->events\[i + 1u\];\$/            (void)0;/"
  # modify of an unknown object passes
  "masks|znet_poll.c|s/^        mp_raise_OSError(MP_ENOENT);\$/        return mp_const_none;/"
  # one slot fewer
  "masks|znet_poll.h|s/^#define ZNPL_WATCH_MAX 32u\$/#define ZNPL_WATCH_MAX 31u/"
  # a closed socket answers nothing instead of POLLNVAL
  "stale_handles|znet_socket.c|s/^    \*ready = ZNSK_READY_NVAL;\$/    *ready = 0;/"
  # a stale identity raises
  "stale_handles|znet_socket.c|/^int znsk_ready/,/^}/ s/^        return 0;\$/        return MP_EBADF;/"
  # the owner check is gone
  "stale_handles|znet_socket.c|/^int znsk_ready/,/^}/ s/if (!owner_ok(self)) {/if (0) {/"
  # a closed socket is asked anyway
  "stale_handles|znet_socket.c|/^int znsk_ready/,/^}/ s/if (!self->open) {/if (0) {/"
  # a service bit outside the four is passed on
  "service_defects|znet_socket.c|s/if (rc != 0 || (bits \& ~ZNSK_READY_MASK) != 0) {/if (rc != 0) {/"
  # a service error other than BADF is passed on as no readiness
  "service_defects|znet_socket.c|s/if (rc != 0 || (bits \& ~ZNSK_READY_MASK) != 0) {/if (rc < -ZNSK_E_IO || (bits \& ~ZNSK_READY_MASK) != 0) {/"
  # a call from inside a pass is let through
  "reentrancy|znet_poll.c|s/^    if (self->busy) {\$/    if (0) {/"
  # the poller stays busy after an exception
  "stale_handles|znet_poll.c|/^static mp_obj_t znpl_poll(/,/^}/ s/^    self->busy = false;\$/    (void)0;/"
  # the poller stays busy after a pass
  "object_results|znet_poll.c|/^static mp_obj_t znpl_poll(/,/^}/ s/^        self->busy = false;\$/        (void)0;/"
  # a socket is always writable
  "masks|znet_socket.c|s/^    \*ready = bits;\$/    *ready = bits | ZNSK_READY_OUT;/"
)

mkdir -p "$work"
if [ ! -d "$work/mp" ]; then
  cp -R --no-preserve=mode "$mpy" "$work/mp"
fi
mkdir -p "$work/mp/ports/unix/variants/$variant"
cp -R "$here/unix-variant/." "$work/mp/ports/unix/variants/$variant/"

build() { # runtime directory
  # Delete qstr.i.last so make preprocesses all sources; the incremental
  # one-source path trips makeqstrdefs.py when a header comes first.
  rm -f "$work/mp/ports/unix/build-$variant/genhdr/qstr.i.last"
  make -C "$work/mp/ports/unix" -j"$jobs" VARIANT=$variant \
    USER_C_MODULES="$here/usermod" ZENIBA_RUNTIME_DIR="$1" ZENIBA_NET_DIR="$1" >> "$work/build-log" 2>&1 || { cat "$work/build-log"; return 1; }
}
exe=$work/mp/ports/unix/build-$variant/micropython
runtime_copy() { # stable directory; other files stay for incremental builds
  mkdir -p "$1"
  cp -f "$runtime"/znet_socket.[ch] "$runtime"/znet_poll.[ch] "$runtime"/zeniba_ipc_py.h "$root/firmware/net/net_abi.h" "$1/"
  chmod -R u+w "$1"
}
restore_runtime() { # file name
  if [ "$1" = net_abi.h ]; then
    cp -f "$root/firmware/net/$1" "$work/runtime/$1"
  else
    cp -f "$runtime/$1" "$work/runtime/$1"
  fi
}
verify_runtime() {
  local f
  for f in znet_socket.c znet_socket.h znet_poll.c znet_poll.h zeniba_ipc_py.h; do
    cmp -s "$runtime/$f" "$work/runtime/$f" || { echo "FAIL runtime $f differs from the original"; status=1; }
  done
  cmp -s "$root/firmware/net/net_abi.h" "$work/runtime/net_abi.h" || { echo "FAIL runtime net_abi.h differs from the original"; status=1; }
}

status=0
runtime_copy "$work/runtime"
build "$work/runtime"
echo "ok   unix port built"

run_test() { # output file
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 600 "$exe" "$here/test_poll.py" > "$1" 2>&1
}
rc=0
run_test "$work/test-log" || rc=$?
cat "$work/test-log"
if [ "$rc" -ne 0 ]; then echo "FAIL test run (exit $rc)"; exit 1; fi
echo "ok   test run (status 0)"

if [ -n "${NO_MUTANTS:-}" ]; then
  exit 0
fi

n=0
for entry in "${mutants[@]}"; do
  n=$((n+1))
  expect=${entry%%|*}
  rest=${entry#*|}
  file=${rest%%|*}
  edit=${rest#*|}
  # Mutants are planted in the ONE stable runtime directory in place,
  # rebuilt, run, and the original file is always restored afterwards.
  cp -f "$runtime/$file" "$work/runtime/$file"
  sed -i "$edit" "$work/runtime/$file"
  if cmp -s "$runtime/$file" "$work/runtime/$file"; then
    restore_runtime "$file"
    echo "FAIL mutant $n did not apply"
    status=1
    continue
  fi
  if ! build "$work/runtime"; then
    restore_runtime "$file"
    echo "FAIL mutant $n does not build"
    status=1
    continue
  fi
  rc=0
  run_test "$work/mutant$n.log" || rc=$?
  restore_runtime "$file"
  if [ "$rc" -eq 0 ]; then
    echo "FAIL mutant $n was not caught"; status=1
  elif grep -q "^FAIL $expect\$" "$work/mutant$n.log"; then
    echo "ok   mutant $n caught by: $expect"
  else
    grep -A3 '^FAIL' "$work/mutant$n.log" || tail -n 20 "$work/mutant$n.log"
    echo "FAIL mutant $n failed elsewhere (exit $rc)"; status=1
  fi
done
verify_runtime

if [ "$status" -eq 0 ]; then
  echo "poll host tests: ok"
fi
exit "$status"
