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
    -DZF_LOCK_TIMEOUT_US=1000000 -DZF_QUIESCE_TIMEOUT_US=200000 -DZF_PARK_TIMEOUT_US=200000 \
    "$here/tests/host_flash.c" "$here/tests/host_sim.c" "$here/zeniba_flash.c" "$here/zeniba_blockdev.c" \
    "$out/lfs2.o" "$out/lfs2_util.o" -o "$out/host_flash"
"$cc" -std=c11 -Wall -Wextra -Werror -I"$here" "$here/tests/host_layout.c" -o "$out/host_layout"

# Mutants: copies of the service with one rule broken. Each must make
# host_flash fail, which shows the simulation detects that rule.
#   stack     masked section on the caller's (PSRAM) stack
#   park      no lockout of the other core
#   dma       no DMA wait before parking (the masked check alone)
#   dmamask   no DMA check or gating with both cores held
#   qmi       no QMI restore
#   verify    no read-back
#   onepass   one pass over the DMA registers instead of an agreeing pair
#   gate      no gating of armed XIP/PSRAM channels
#   allbits   agreement on every busy bit (restarting SRAM channels block writes)
mutate() {
    name=$1
    file=$2
    from=$3
    to=$4
    dir="$out/mutant-$name.d"
    mkdir -p "$dir"
    cp "$here/zeniba_flash.c" "$here/zeniba_flash_dma.h" "$dir/"
    grep -qF -- "$from" "$here/$file" || { echo "mutant $name: pattern not found" >&2; exit 1; }
    awk -v f="$from" -v t="$to" '{ i = index($0, f); if (i) { $0 = substr($0, 1, i - 1) t substr($0, i + length(f)) } print }' \
        "$here/$file" > "$dir/$file"
    "$cc" -std=c11 -O2 -w -pthread -I"$dir" -I"$here" -I"$here/tests" -I"$lfs" \
        -DZF_LOCK_TIMEOUT_US=1000000 -DZF_QUIESCE_TIMEOUT_US=200000 -DZF_PARK_TIMEOUT_US=200000 \
        "$here/tests/host_flash.c" "$here/tests/host_sim.c" "$dir/zeniba_flash.c" "$here/zeniba_blockdev.c" \
        "$out/lfs2.o" "$out/lfs2_util.o" -o "$out/mutant-$name"
}
mutate stack zeniba_flash.c 'zf_port_run_on_sram_stack(run_masked);' 'run_masked();'
mutate park zeniba_flash.c 'int parked = zf_port_park_peer(ZF_PARK_TIMEOUT_US);' 'int parked = 0;'
mutate dma zeniba_flash.c 'zf_port_xip_dma_busy()' '0'
mutate dmamask zeniba_flash.c 'if (!zf_port_dma_quiesce(&gated)) {' 'gated = 0; if (0) {'
mutate qmi zeniba_flash.c 'unit.qmi_repaired = zf_port_qmi_restore(&saved) ? 1u : 0u;' '(void)saved;'
mutate verify zeniba_flash.c 'return memcmp(f, expected, len) == 0;' 'return true;'
mutate onepass zeniba_flash_dma.h 'uint32_t prev = zf_dma_snapshot(ch);' 'uint32_t prev = zf_dma_snapshot(ch); if (prev == prev) return zf_dma_xip_hazards(ch, ZF_DMA_CHANNELS, also_enabled) == 0;'
mutate allbits zeniba_flash_dma.h 'if ((busy & rel) == (prev & rel)) {' 'if (busy == prev) {'
mutate gate zeniba_flash_dma.h 'uint32_t g = zf_dma_gate();' 'uint32_t g = 0;'
