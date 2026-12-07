#!/bin/sh
# Builds and runs the flash service host tests (task S02).
#   tests/build.sh <littlefs dir> <output dir>
# The flake check passes the pinned MicroPython lib/littlefs.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
lfs=$1
out=$2
cc=${CC:-cc}
mkdir -p "$out"
"$cc" -std=c11 -O2 -c -I"$lfs" "$lfs/lfs2.c" -o "$out/lfs2.o"
"$cc" -std=c11 -O2 -c -I"$lfs" "$lfs/lfs2_util.c" -o "$out/lfs2_util.o"
"$cc" -std=c11 -O2 -g -Wall -Wextra -Werror -pthread -I"$here" -I"$here/tests" -I"$lfs" \
    -DZF_LOCK_TIMEOUT_US=100000 -DZF_QUIESCE_TIMEOUT_US=20000 -DZF_PARK_TIMEOUT_US=50000 \
    "$here/tests/host_flash.c" "$here/tests/host_sim.c" "$here/zeniba_flash.c" \
    "$out/lfs2.o" "$out/lfs2_util.o" -o "$out/host_flash"
"$cc" -std=c11 -Wall -Wextra -Werror -I"$here" "$here/tests/host_layout.c" -o "$out/host_layout"

# Mutants: copies of the service with one rule broken. Each must make
# host_flash fail, which shows the simulation detects that rule.
#   stack     masked section on the caller's (PSRAM) stack
#   park      no lockout of the other core
#   dma       neither DMA check
#   qmi       no QMI restore
#   verify    no read-back
mutate() {
    name=$1
    from=$2
    to=$3
    src="$out/mutant-$name.c"
    grep -qF -- "$from" "$here/zeniba_flash.c" || { echo "mutant $name: pattern not found" >&2; exit 1; }
    awk -v f="$from" -v t="$to" '{ i = index($0, f); if (i) { $0 = substr($0, 1, i - 1) t substr($0, i + length(f)) } print }' \
        "$here/zeniba_flash.c" > "$src"
    "$cc" -std=c11 -O2 -w -pthread -I"$here" -I"$here/tests" -I"$lfs" \
        -DZF_LOCK_TIMEOUT_US=100000 -DZF_QUIESCE_TIMEOUT_US=20000 -DZF_PARK_TIMEOUT_US=50000 \
        "$here/tests/host_flash.c" "$here/tests/host_sim.c" "$src" \
        "$out/lfs2.o" "$out/lfs2_util.o" -o "$out/mutant-$name"
}
mutate stack 'zf_port_run_on_sram_stack(run_masked);' 'run_masked();'
mutate park 'int parked = zf_port_park_peer(ZF_PARK_TIMEOUT_US);' 'int parked = 0;'
mutate dma 'zf_port_xip_dma_busy()' '0'
mutate qmi 'unit.qmi_repaired = zf_port_qmi_restore(&saved) ? 1u : 0u;' '(void)saved;'
mutate verify 'return memcmp(f, expected, len) == 0;' 'return true;'
