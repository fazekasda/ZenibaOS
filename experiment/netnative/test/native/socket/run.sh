#!/usr/bin/env bash
# N57: build and run the socket object host test.
#
# usage: run.sh <repository root> <pinned MicroPython source tree> <work directory>
#
# Builds the pinned MicroPython unix port (variant zeniba-netsocket,
# AddressSanitizer and UBSan) with znet_socket.c and the _zstest binding, runs
# test_socket.py, then plants each mutant below in place in the stable runtime
# copy, rebuilds, restores the original and requires the named case to fail it.
# Writes only below the work directory.
set -euo pipefail

root=$1
mpy=$2
work=$3
here=$(cd "$(dirname "$0")" && pwd)
runtime=$root/firmware/runtime
variant=zeniba-netsocket
jobs=${JOBS:-4}

# Each mutant: the case that must fail first, then a sed expression on
# znet_socket.c.
mutants=(
  "partial_write|s/uint32_t n = len > ZNSK_IO_MAX ? ZNSK_IO_MAX : (uint32_t)len;/uint32_t n = (uint32_t)len;/"
  "partial_write|s/return rc == 0 \&\& n > 0 ? -ZNSK_E_AGAIN : rc;/return rc;/"
  "error_table|s/case ZNSK_E_NETDOWN: return MP_EHOSTUNREACH;/case ZNSK_E_NETDOWN: return MP_EIO;/"
  "service_defects|s/} else if (rc >= -ZNSK_E_IO) {/} else if (rc >= -99) {/"
  "close|s/^    self->open = false;\$/    self->open = true;/"
  "service_failures|s/if (id.slot != self->id.slot || id.generation != self->id.generation) {/if (0) {/"
  "service_failures|s/if (id.slot != slot || id.generation != generation) {/if (0) {/"
  "service_failures|s/^        close_socket(child, false);\$/        (void)child;/"
  "foreign_instance|s/(slot == self->id.slot \&\& generation == self->id.generation)/1/"
  "datagram_boundaries|s/MP_QSTR_readinto), MP_ROM_PTR(\&mp_stream_readinto1_obj)/MP_QSTR_readinto), MP_ROM_PTR(\&mp_stream_readinto_obj)/"
  "datagram_truncation|s/self->truncated = local.truncated != 0 || local.size > (uint32_t)rc;/self->truncated = false;/"
  "nonblocking_modes|s/if (mp_obj_is_true(flag)) {/if (0) {/"
  "connect_flow|s/rc < 0 ? errno_of(-rc) : 0/rc < 0 ? 0 : 0/"
  "multicast|s/a = be32((const uint8_t \*)bufinfo.buf);/a = be32((const uint8_t *)bufinfo.buf + 4);/"
  "multicast|s/if (bufinfo.len != 8) {/if (bufinfo.len != 9) {/"
  "listen_accept|s/^        backlog = ZNSK_BACKLOG_MAX;\$/        backlog = 99;/"
  "listen_accept|s/^        vstr.len = (size_t)rc;\$/        (void)rc;/"
  "recv_and_eof|s/uint32_t cap = n > (mp_int_t)ZNSK_IO_MAX ? ZNSK_IO_MAX : (uint32_t)n;/uint32_t cap = (uint32_t)n;/"
  "finaliser|s/^        close_socket(self, true);\$/        (void)self;/"
  "partial_write|/^static mp_obj_t znsk_connect_method/,/^}/ s/if (rc < 0) {/if (rc < 0 \&\& rc != -ZNSK_E_INPROGRESS) {/"
  "bad_arguments|s/if ((flags \& ~ZNSK_MSG_DONTWAIT) != 0) {/if ((flags \& ~0xff) != 0) {/"
  "constructor|s/(void)service->close(service_ctx, \&self->id);/(void)0;/"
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
  cp -f "$runtime/$1" "$work/runtime/$1"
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
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 600 "$exe" "$here/test_socket.py" > "$1" 2>&1
}
rc=0
run_test "$work/test-log" || rc=$?
cat "$work/test-log"
if [ "$rc" -ne 0 ]; then echo "FAIL test run (exit $rc)"; exit 1; fi
echo "ok   test run (status 0)"

for m in $(seq 1 "${#mutants[@]}"); do
  entry=${mutants[m-1]}
  expect=${entry%%|*}
  edit=${entry#*|}
  # Mutants are planted in the ONE stable runtime directory in place,
  # rebuilt, run, and the original file is always restored afterwards.
  cp -f "$runtime/znet_socket.c" "$work/runtime/znet_socket.c"
  sed -i "$edit" "$work/runtime/znet_socket.c"
  if cmp -s "$runtime/znet_socket.c" "$work/runtime/znet_socket.c"; then
    restore_runtime znet_socket.c
    echo "FAIL mutant $m did not apply"
    status=1
    continue
  fi
  if ! build "$work/runtime"; then
    restore_runtime znet_socket.c
    echo "FAIL mutant $m does not build"
    status=1
    continue
  fi
  rc=0
  run_test "$work/mutant$m.log" || rc=$?
  restore_runtime znet_socket.c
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
  echo "socket host tests: ok"
fi
exit "$status"
