#!/bin/sh
# Builds and runs the flash service host tests (task S02).
#   tests/build.sh [--jobs N] <littlefs dir> <output dir> [<tinyusb src> <unpatched tinyusb src> [<sdk regs include>]]
# The flake check passes the pinned MicroPython lib/littlefs, and the pinned
# TinyUSB src tree with and without experiment/storage/c/tinyusb-msc-sense.patch.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
. "$here/tests/jobs.sh"
jobs=1
if [ "${1:-}" = --jobs ]; then
    jobs=$2
    shift 2
fi
lfs=$1
out=$2
tusb=${3:-}
tusb_unpatched=${4:-}
sdk_regs=${5:-}
cc=${CC:-cc}
mkdir -p "$out"
# The flags the image's MicroPython build compiles littlefs with
# (extmod/extmod.mk), minus LFS2_NO_MALLOC: the tests let littlefs allocate.
lfs_flags="-DLFS2_NO_DEBUG -DLFS2_NO_WARN -DLFS2_NO_ERROR -DLFS2_NO_ASSERT"
start "$cc" -std=c11 -O2 -c $lfs_flags -I"$lfs" "$lfs/lfs2.c" -o "$out/lfs2.o"
start "$cc" -std=c11 -O2 -c $lfs_flags -I"$lfs" "$lfs/lfs2_util.c" -o "$out/lfs2_util.o"
# host_flash's own objects. The mutants of zeniba_flash.c link them too.
flash_flags="-std=c11 -O2 -pthread $lfs_flags"
flash_flags="$flash_flags -DZF_LOCK_TIMEOUT_US=1000000 -DZF_QUIESCE_TIMEOUT_US=200000 -DZF_PARK_TIMEOUT_US=200000"
host_objects=
for c in tests/host_flash tests/host_sim tests/host_dma_model zeniba_flash zeniba_blockdev; do
    start "$cc" $flash_flags -g -Wall -Wextra -Werror -I"$here" -I"$here/tests" -I"$lfs" \
        -c "$here/$c.c" -o "$out/${c#tests/}.o"
    [ "$c" = zeniba_flash ] || host_objects="$host_objects $out/${c#tests/}.o"
done
host_objects="$host_objects $out/lfs2.o $out/lfs2_util.o"
finish
start "$cc" -pthread "$out/zeniba_flash.o" $host_objects -o "$out/host_flash"
start "$cc" -std=c11 -Wall -Wextra -Werror -I"$here" "$here/tests/host_layout.c" -o "$out/host_layout"

# USB disk mode through the TinyUSB MSC class driver itself.
host_msc() {
    start "$cc" -std=c11 -O2 -g -w -pthread -I"$here" -I"$here/tests" -I"$1" \
        -DZF_LOCK_TIMEOUT_US=1000000 -DZF_QUIESCE_TIMEOUT_US=200000 -DZF_PARK_TIMEOUT_US=200000 \
        "$here/tests/host_msc.c" "$here/tests/host_msc_cb.c" "$here/tests/host_sim.c" "$here/zeniba_flash.c" \
        "$here/zeniba_blockdev.c" -o "$2"
}
if [ -n "$sdk_regs" ]; then
    start "$cc" -std=c11 -Wall -Wextra -Werror -I"$here" -I"$sdk_regs" "$here/tests/host_dma_regs.c" -o "$out/host_dma_regs"
fi
if [ -n "$tusb" ]; then
    host_msc "$tusb" "$out/host_msc"
    # The pinned driver as it was: the host would read 02/3A/00. Must fail.
    host_msc "$tusb_unpatched" "$out/mutant-tinyusb"
    # The patched driver without its command-scope calls: a WRITE10 sent
    # again after a reset inherits the abandoned one's busy count. Must fail.
    rm -rf "$out/tusb-noscope"
    cp -R "$tusb" "$out/tusb-noscope"
    chmod -R u+w "$out/tusb-noscope"
    sed -i '/tud_msc_new_command_cb(); \/\/ ZenibaOS S02/d' "$out/tusb-noscope/class/msc/msc_device.c"
    if grep -q 'tud_msc_new_command_cb();' "$out/tusb-noscope/class/msc/msc_device.c"; then
        echo "mutant cmdscope: calls left" >&2
        exit 1
    fi
    host_msc "$out/tusb-noscope" "$out/mutant-cmdscope"
fi

# Mutants: copies of the service with one rule broken. Each must make
# host_flash fail, which shows the simulation detects that rule.
#   stack     masked section on the caller's (PSRAM) stack
#   park      no lockout of the other core
#   dma       no DMA wait before parking (the masked check alone)
#   dmamask   no DMA check with both cores held
#   busy      a busy flash channel admitted
#   chain     chains into a flash channel ignored
#   span      transfer spans ignored (current address only)
#   order     TRANS_COUNT read after both addresses, once (review of 380bf09, finding 1)
#   guard     the DMA ownership guard not checked (review of 9b6aaec)
#   maxcount  one run of the larger of count and reload, as before that review
#   cycle     chain cycles not unbounded (finding 2)
#   starts    a channel's predecessors' own starts not counted
#   double    REV without INCR (double stride) taken as a fixed address
#   qmiread   the QMI (DIRECT_RX) not protected
#   reprogram channels writing DMA or flash-interface registers ignored
#   qmi       no QMI restore
#   verify    no read-back
#   stats     statistics updated, copied and cleared without their lock
# (mutant-tinyusb and mutant-cmdscope are host_msc against altered drivers.)
# mutate <name> <file> <from> <to> [<from2> <to2>]: each pattern must occur.
mutate() {
    name=$1
    file=$2
    dir="$out/mutant-$name.d"
    mkdir -p "$dir"
    cp "$here/zeniba_flash.c" "$here/zeniba_flash_dma.h" "$dir/"
    cp "$here/$file" "$dir/$file.in"
    shift 2
    while [ "$#" -ge 2 ]; do
        from=$1
        to=$2
        shift 2
        grep -qF -- "$from" "$dir/$file.in" || { echo "mutant $name: pattern not found: $from" >&2; exit 1; }
        awk -v f="$from" -v t="$to" '{ i = index($0, f); if (i) { $0 = substr($0, 1, i - 1) t substr($0, i + length(f)) } print }' \
            "$dir/$file.in" > "$dir/$file"
        cp "$dir/$file" "$dir/$file.in"
    done
    if [ "$file" = zeniba_flash.c ]; then
        start "$cc" $flash_flags -w -I"$dir" -I"$here" -I"$here/tests" -I"$lfs" \
            "$dir/zeniba_flash.c" $host_objects -o "$out/mutant-$name"
        return
    fi
    # The tests compile the mutated header too.
    start "$cc" $flash_flags -w -I"$dir" -I"$here" -I"$here/tests" -I"$lfs" \
        "$here/tests/host_flash.c" "$here/tests/host_sim.c" "$here/tests/host_dma_model.c" "$dir/zeniba_flash.c" \
        "$here/zeniba_blockdev.c" "$out/lfs2.o" "$out/lfs2_util.o" -o "$out/mutant-$name"
}
mutate stack zeniba_flash.c 'zf_port_run_on_sram_stack(run_masked);' 'run_masked();'
mutate park zeniba_flash.c 'int parked = zf_port_park_peer(ZF_PARK_TIMEOUT_US);' 'int parked = 0;'
mutate dma zeniba_flash.c 'while ((verdict = zf_port_dma_check(&offender)) != 0) {' 'while ((verdict = 0) != 0) {'
mutate dmamask zeniba_flash.c 'int verdict = zf_port_dma_check(&offender);' 'int verdict = 0; (void)zf_port_dma_check;'
mutate busy zeniba_flash_dma.h 'busy |= 1u << i;' '(void)busy;'
mutate chain zeniba_flash_dma.h '                chained |= 1u << i;' '                (void)chained;'
mutate span zeniba_flash_dma.h '    if (step == ZF_STEP_FIXED || beats == 1) {' '    if (1) {'
mutate order zeniba_flash_dma.h '        ch[i].trans_count = ZF_DMA_TRANS_COUNT(i);' '' \
    '        ch[i].write_addr = ZF_DMA_WRITE_ADDR(i);' \
    '        ch[i].write_addr = ZF_DMA_WRITE_ADDR(i); ch[i].trans_count = ZF_DMA_TRANS_COUNT(i);'
mutate guard zeniba_flash_dma.h '    if (!ZF_DMA_GUARDED()) {' '    if (0 && !ZF_DMA_GUARDED()) {'
mutate maxcount zeniba_flash_dma.h \
    '            beats = count + (uint64_t)(uint32_t)starts[i] * (uint32_t)(reload != 0 ? reload : 1u);' \
    '            beats = count > reload ? count : reload;'
mutate cycle zeniba_flash_dma.h '            unbounded[x] = true;' '            (void)unbounded;'
mutate starts zeniba_flash_dma.h '                    s += 1u + starts[j];' '                    s += 1u;'
mutate double zeniba_flash_dma.h '    return rev ? ZF_STEP_DOUBLE : ZF_STEP_FIXED;' '    return ZF_STEP_FIXED;'
mutate qmiread zeniba_flash_dma.h '           || zf_span_hits(s, ZF_XIP_QMI_BASE, ZF_XIP_QMI_BASE + ZF_APB_BLOCK);' '           ;'
mutate reprogram zeniba_flash_dma.h 'reprogram |= 1u << i;' '(void)reprogram;'
mutate qmi zeniba_flash.c 'unit.qmi_repaired = zf_port_qmi_restore(&saved) ? 1u : 0u;' '(void)saved;'
mutate verify zeniba_flash.c 'return memcmp(f, expected, len) == 0;' 'return true;'
mutate stats zeniba_flash.c '    return zf_port_stats_lock();' '    return 0;'
finish
