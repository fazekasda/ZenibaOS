#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# The badge-side file steps of the P08 bench procedure
# (docs/lifecycle-gate.md#bench-procedure). Run each on stock firmware
# except `install`, which also runs on stock firmware before the P08 image
# is flashed.
#
#   bench.sh record              list the LittleFS root, back up every entry
#                                twice and compare the copies, copy off any
#                                provisioning already there and read it back
#                                byte for byte; mark the record complete last
#   bench.sh install             install $BENCH/zeniba-net.json and
#                                $BENCH/zeniba-ca.der and read them back
#   bench.sh restore [CAPTURE...]
#                                put the originals back and read them back,
#                                delete only what the bench installed and the
#                                /p08-* directories the captures name, list
#                                the root again and compare
#   bench.sh finish              delete $BENCH after a verified restore
#
# BENCH names the private directory (mode 700) and DEV the badge's serial
# port. MPREMOTE overrides the mpremote command. Every step stops at the
# first failure and keeps $BENCH. Nothing here prints the contents of a
# file: copies are compared with cmp -s or diff -rq into /dev/null, and only
# names are listed.
#
# State in $BENCH, each file written only after what it vouches for:
#   record-complete  every root entry backed up and checked; install and
#                    restore need it, and record refuses to run again
#   installed        install began: the badge may differ from the record
#   restored         the last install or restore attempt was a restore and
#                    ended verified. install and restore delete it first,
#                    before any check that can stop them (DEV included), so an attempt
#                    that fails, even on a bad argument, never leaves an
#                    earlier success behind. finish needs it

set -euo pipefail

: "${BENCH:?set BENCH to the private bench directory}"
read -r -a MP <<< "${MPREMOTE:-mpremote}"
PROVISIONING=(zeniba-net.json zeniba-ca.der)
RUN_DIR='^/p08-[0-9a-f]{8}$'
# The LittleFS root without mount points, sorted, as one repr() line.
ROOT_LIST=$'import os\ntry:\n    import vfs\n    m = [p[1:] for _, p in vfs.mount()]\nexcept Exception:\n    m = []\nprint(repr(sorted(n for n in os.listdir(\'/\') if n not in m)))'

die() {
    echo "bench: STOP: $*" >&2
    echo "bench: $BENCH and everything in it are kept" >&2
    exit 1
}

# DEV is checked inside each step, after install and restore have voided
# any earlier restore, so a missing DEV cannot leave that success standing.
need_dev() {
    [ -n "${DEV:-}" ] || die "set DEV to the badge serial port"
}

mp() {
    "${MP[@]}" connect "$DEV" "$@"
}

# The LittleFS root, one name per line, sorted.
root_names() {
    local raw
    # Mount points (/rom and /system on stock 3.x, /system on ZenibaOS)
    # appear in the root listing but are not the LittleFS volume: leave
    # them out of the record and of every later comparison.
    raw=$(mp exec "$ROOT_LIST") || return 1
    python3 -I -c '
import ast, sys
lines = [l for l in sys.stdin.read().splitlines() if l.startswith("[")]
if len(lines) != 1:
    sys.exit("bench: no single listing in the mpremote output")
for name in ast.literal_eval(lines[0]):
    print(name)
' <<< "$raw"
}

# Copies :/name to a fresh local file and compares it with `want`.
same_on_badge() {
    local name=$1 want=$2 got="$BENCH/readback.tmp"
    rm -f "$got"
    mp cp ":/$name" "$got" > /dev/null || { rm -f "$got"; return 1; }
    if cmp -s "$want" "$got"; then
        rm -f "$got"
        return 0
    fi
    rm -f "$got"
    return 1
}

listed() {
    grep -qxF -- "$1" "$2"
}

# The first thing install and restore do: from this attempt on, no earlier
# restore vouches for the badge. A failure here stops the step.
invalidate_restored() {
    if [ -d "$BENCH" ]; then
        rm -f -- "$BENCH/restored" || die "could not remove $BENCH/restored"
    fi
    [ ! -e "$BENCH/restored" ] || die "$BENCH/restored is still there"
}

check_bench() {
    [ -d "$BENCH" ] || die "$BENCH is not a directory"
    [ "$(stat -c %a "$BENCH")" = 700 ] || die "$BENCH must be mode 700"
}

record() {
    need_dev
    check_bench
    [ ! -e "$BENCH/record-complete" ] || die "this bench was already recorded"
    [ ! -e "$BENCH/installed" ] || die "install ran without a complete record; restore by hand from $BENCH"
    # A record that stopped part way left only copies; the badge has not
    # changed since. Start it over.
    rm -rf -- "$BENCH/root-before.txt" "$BENCH/root-before.tmp" "$BENCH/littlefs" "$BENCH/verify"
    for f in "${PROVISIONING[@]}"; do
        rm -f -- "$BENCH/original-$f"
    done
    root_names > "$BENCH/root-before.tmp" || die "could not list the badge root"
    mv "$BENCH/root-before.tmp" "$BENCH/root-before.txt"
    mkdir "$BENCH/littlefs"
    while IFS= read -r name; do
        mp cp -r ":/$name" "$BENCH/littlefs/" > /dev/null || die "backup of /$name failed"
        [ -e "$BENCH/littlefs/$name" ] || die "backup of /$name is missing"
        # Read it off the badge a second time and compare the two copies.
        rm -rf -- "$BENCH/verify"
        mkdir "$BENCH/verify"
        mp cp -r ":/$name" "$BENCH/verify/" > /dev/null || die "second read of /$name failed"
        diff -r -q -- "$BENCH/littlefs/$name" "$BENCH/verify/$name" > /dev/null 2>&1 \
            || die "the two copies of /$name differ"
    done < "$BENCH/root-before.txt"
    rm -rf -- "$BENCH/verify"
    for f in "${PROVISIONING[@]}"; do
        if listed "$f" "$BENCH/root-before.txt"; then
            mp cp ":/$f" "$BENCH/original-$f" > /dev/null || die "copy of /$f failed"
            same_on_badge "$f" "$BENCH/original-$f" || die "/$f did not read back the same"
            echo "bench: kept the badge's own /$f"
        fi
    done
    touch "$BENCH/record-complete"
    echo "bench: recorded $(wc -l < "$BENCH/root-before.txt") root entries; nothing on the badge changed"
}

need_record() {
    [ -f "$BENCH/record-complete" ] || die "no complete record: run record first"
}

install() {
    # The badge may differ from the record after this: restore is due, and
    # no earlier restore counts, even if a check below stops the install.
    invalidate_restored
    need_dev
    check_bench
    need_record
    for f in "${PROVISIONING[@]}"; do
        [ -f "$BENCH/$f" ] || die "$BENCH/$f is missing"
        if listed "$f" "$BENCH/root-before.txt"; then
            [ -f "$BENCH/original-$f" ] || die "the badge had /$f but no original copy exists"
        fi
    done
    touch "$BENCH/installed"
    for f in "${PROVISIONING[@]}"; do
        mp cp "$BENCH/$f" ":/$f" > /dev/null || die "install of /$f failed; run restore"
        same_on_badge "$f" "$BENCH/$f" || die "/$f did not read back the same; run restore"
    done
    echo "bench: installed ${PROVISIONING[*]}"
}

restore() {
    # This attempt may change the badge: an earlier success no longer
    # counts, even if a check below stops this attempt.
    invalidate_restored
    need_dev
    check_bench
    need_record
    for capture in "$@"; do
        [ -f "$capture" ] || die "capture $capture not found"
    done
    root_names > "$BENCH/root-now.txt" || die "could not list the badge root"
    for f in "${PROVISIONING[@]}"; do
        if [ -f "$BENCH/original-$f" ]; then
            mp cp "$BENCH/original-$f" ":/$f" > /dev/null || die "putting back /$f failed"
            same_on_badge "$f" "$BENCH/original-$f" || die "/$f is not the original byte for byte"
            echo "bench: /$f restored and verified"
        elif listed "$f" "$BENCH/root-before.txt"; then
            die "the badge had /$f but there is no original copy"
        elif listed "$f" "$BENCH/root-now.txt"; then
            # Delete only the file the bench installed.
            if ! { [ -f "$BENCH/$f" ] && same_on_badge "$f" "$BENCH/$f"; }; then
                die "/$f is not the file the bench installed; left alone"
            fi
            mp rm ":/$f" > /dev/null || die "deleting /$f failed"
            echo "bench: /$f deleted"
        fi
    done
    # Run directories: new since the record and named by a SETUP line of
    # one of this session's captures. Without a capture (install stopped
    # before any run) there are none.
    : > "$BENCH/run-dirs.txt"
    if [ "$#" -gt 0 ]; then
        { grep -hoE 'SETUP wrote [0-9]+ package files under /p08-[0-9a-f]{8}$' -- "$@" || true; } \
            | sed 's/.* under //' | sort -u > "$BENCH/run-dirs.txt"
    fi
    root_names > "$BENCH/root-now.txt" || die "could not list the badge root"
    while IFS= read -r name; do
        listed "$name" "$BENCH/root-before.txt" && continue
        if [[ "/$name" =~ $RUN_DIR ]] && listed "/$name" "$BENCH/run-dirs.txt"; then
            mp rm -r ":/$name" > /dev/null || die "deleting /$name failed"
            echo "bench: /$name deleted (left by a run of this session)"
        else
            echo "bench: /$name is new but no capture names it; left alone"
        fi
    done < "$BENCH/root-now.txt"
    root_names > "$BENCH/root-after.txt" || die "could not list the badge root"
    if ! diff -u "$BENCH/root-before.txt" "$BENCH/root-after.txt"; then
        die "the root differs from the record (above); compare with $BENCH/littlefs"
    fi
    touch "$BENCH/restored"
    echo "bench: restore verified: provisioning matches the record byte for byte and the root listing is unchanged"
}

finish() {
    need_dev
    check_bench
    [ -f "$BENCH/restored" ] || die "no verified restore since the last install or restore attempt"
    rm -rf -- "$BENCH"
    echo "bench: deleted the bench directory"
}

case "${1:-}" in
    record) record ;;
    install) install ;;
    restore) shift; restore "$@" ;;
    finish) finish ;;
    *) echo "usage: bench.sh record|install|restore [CAPTURE...]|finish" >&2; exit 2 ;;
esac
