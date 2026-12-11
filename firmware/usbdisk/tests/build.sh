#!/bin/sh
# Builds the S05 host tests and their mutants.
#   tests/build.sh [--jobs N] <output dir> <tinyusb src (S02 + S05 patches)> <tinyusb src (S02 patch only)>
# The flake check passes the pinned TinyUSB tree with the patches applied.
set -eu
here=$(cd "$(dirname "$0")/.." && pwd)
storage=$here/../storage
. "$storage/tests/jobs.sh"
jobs=1
if [ "${1:-}" = --jobs ]; then
    jobs=$2
    shift 2
fi
out=$1
tusb=$2
tusb_s02=$3
cc=${CC:-cc}
mkdir -p "$out"

# host_disk: the TinyUSB class driver, the image's msc_disk.c (ZD_HOST), the
# ownership module, the S02 block rules and flash service on the simulation.
build() {
    # build <output> <tinyusb src> <msc_disk.c> <zeniba_disk.c>
    start "$cc" -std=c11 -O2 -g -w -pthread -DZD_HOST -I"$here" -I"$storage" -I"$storage/tests" -I"$2" \
        -DZF_LOCK_TIMEOUT_US=1000000 -DZF_QUIESCE_TIMEOUT_US=200000 -DZF_PARK_TIMEOUT_US=200000 \
        "$here/tests/host_disk.c" "$3" "$4" "$storage/tests/host_sim.c" "$storage/zeniba_flash.c" \
        "$storage/zeniba_blockdev.c" -o "$1"
}
build "$out/host_disk" "$tusb" "$here/msc_disk.c" "$here/zeniba_disk.c"

# Mutants: each removes one S05 rule and must make host_disk fail.
#   range     TinyUSB without the S05 whole-command check: a WRITE10 that
#             straddles the last block writes its first block
#   gate      msc_disk.c serves blocks whatever the owner: a normal boot's
#             host reads and writes the partition under the firmware
#   firmware  zeniba_disk.c lets firmware reach the partition the host owns
#   eject     the eject leaves the host in charge: writes continue
#   export    zd_export() skips its checks
build "$out/mutant-range" "$tusb_s02" "$here/msc_disk.c" "$here/zeniba_disk.c"
mutate() {
    # mutate <name> <file> <from> <to>: the pattern must occur exactly once.
    name=$1
    file=$2
    dir="$out/mutant-$name.d"
    mkdir -p "$dir"
    n=$(grep -cF -- "$3" "$here/$file" || true)
    [ "$n" -eq 1 ] || { echo "mutant $name: pattern found $n times: $3" >&2; exit 1; }
    awk -v f="$3" -v t="$4" '{ i = index($0, f); if (i) { $0 = substr($0, 1, i - 1) t substr($0, i + length(f)) } print }' \
        "$here/$file" > "$dir/$file"
    msc=$here/msc_disk.c
    zd=$here/zeniba_disk.c
    [ "$file" = msc_disk.c ] && msc=$dir/msc_disk.c
    [ "$file" = zeniba_disk.c ] && zd=$dir/zeniba_disk.c
    build "$out/mutant-$name" "$tusb" "$msc" "$zd"
}
mutate gate msc_disk.c '    return zd_state() == ZD_EXPORTED;' '    return true;'
mutate firmware zeniba_disk.c '    if (state == ZD_FIRMWARE) {' '    if (1) {'
mutate eject zeniba_disk.c '        state = ZD_EJECTED;' '        (void)0;'
mutate export zeniba_disk.c '    if (zd_port_fat_mounted()) {' '    if (0) {'
finish
