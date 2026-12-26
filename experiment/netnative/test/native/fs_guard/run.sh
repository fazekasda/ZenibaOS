#!/usr/bin/env bash
# The lock around FatFs and littlefs (firmware/runtime/zeniba_fs_guard.c), and what two
# cores share in MicroPython's file system layer above it (patches/fs-shared-path.patch).
#
# usage: run.sh <repository root> <pinned MicroPython source tree> <work directory>
#
# Links the pinned unix port, with threads, both filesystems and the patch of the VM
# abort, as the native images link the guard. Then plants defects. Each must fail in
# the case named for it, and say so: a run that only reaches the time limit counts as
# not caught. The limit is for a test that hangs, not for a slow machine.
set -euo pipefail

root=$1
mpy=$2
work=$3
here=$(cd "$(dirname "$0")" && pwd)
jobs=${JOBS:-4}
variant=zeniba-netnative
port=$work/mp/ports/unix
exe=$port/build-$variant/micropython
guard=zeniba_fs_guard.c
status=0
limit=300

mkdir -p "$work/src" "$work/mods"
cp -R --no-preserve=mode "$mpy" "$work/mp"
mkdir -p "$port/variants/$variant"
cp -R "$here/../unix-variant/." "$port/variants/$variant/"
patch -s -p1 --fuzz=0 --no-backup-if-mismatch -d "$work/mp" < "$root/experiment/netnative/patches/k16-vm-abort-gate.patch"
shared=$root/experiment/netnative/patches/fs-shared-path.patch
patch -s -p1 --fuzz=0 --no-backup-if-mismatch -d "$work/mp" < "$shared"
cp -R "$work/mp/extmod" "$work/extmod"
cp -R "$here/usermod" "$work/mods/fsgtest"
cp -R "$here/../stuck/usermod/k16test" "$work/mods/k16test"
chmod -R u+w "$work/mods"

build() {
  wraps=$(sed -n 's/^WRAP([a-z0-9_A-Z]*, \([a-z0-9_]*\), (.*$/-Wl,--wrap=\1/p' "$work/src/$guard" | tr '\n' ' ')
  rm -f "$exe"
  touch "$work/mods/fsgtest/fsgtest.c"
  # In the environment, so that the variant adds its sanitizers to it.
  CFLAGS_EXTRA="-DMICROPY_ENABLE_VM_ABORT=1 -DMICROPY_PY_OS_SYNC=1" \
    make -C "$port" -j"$jobs" VARIANT=$variant USER_C_MODULES="$work/mods" MICROPY_PY_THREAD=1 MICROPY_VFS_FAT=1 \
    MICROPY_VFS_LFS2=1 FSG_SRC="$work/src" FSG_STUCK="$root/experiment/netnative/stuck" FSG_WRAP="$wraps" \
    > "$work/build-log" 2>&1 || { tail -n 30 "$work/build-log"; return 1; }
}
run() {
  local rc=0 start=$SECONDS
  ASAN_OPTIONS=detect_leaks=0 timeout -k 5 "$2" "$exe" -X heapsize=64M "$here/test_fs_guard.py" $3 > "$1" 2>&1 || rc=$?
  took=$((SECONDS - start))
  return "$rc"
}

cp "$root/firmware/runtime/$guard" "$work/src/"
chmod u+w "$work/src/$guard"
build
rc=0
run "$work/log" "$limit" "" || rc=$?
cat "$work/log"
echo "the test took $took s of $limit s"
[ "$rc" -eq 0 ] || { echo "FAIL test run (exit $rc)"; exit 1; }

# <case that must fail>@<what the test does not look at>@<sed expression>[@<file in extmod>]
# Without a file the defect is in the guard. "unpatched" takes the whole patch out.
# Without the look at the scheduler in the block device, the callback and the abort have
# to notice the missing lock on their own.
nosched="s/^        mp_sched_lock();//;s/^        mp_sched_unlock();//"
mutants=(
  "exclusive_fat@lock@s/^    if (!mp_thread_recursive_mutex_lock(&fs_mutex, 0)) {/    if (false) {/;/^    mp_thread_recursive_mutex_unlock/d"
  "exclusive_fat@@/zsr_enter();/d;/zsr_leave();/d"
  "setup@@/^    mp_thread_recursive_mutex_init/d"
  "exception@@s/^    nlr_push_jump_callback(node, fs_leave);/    (void)node;/;s/nlr_pop_jump_callback(true);/fs_leave(\&node);/"
  "held@@$nosched"
  "callback_waits@sched@$nosched"
  "abort_waits@sched callback@$nosched"
  "core1_scheduler@@/get_core_num() == 0/{N;s/get_core_num() == 0\(.*mp_sched_\)/true\1/}"
  "busy@@s/interrupts_disabled())/interrupts_disabled() \&\& false)/"
  "busy@@/interrupts_disabled())/{n;N;N;d}"
  "busy@@/^WRAP(FRESULT, f_close,/s/WAITS/RAISES/"
  "busy@@/^WRAP(int, lfs2_file_close,/s/WAITS/RAISES/"
  "busy@@/^WRAP(int, lfs2_file_opencfg,/s/-MP_EBUSY/RAISES/"
  "held@@/^WRAP(DRESULT, disk_ioctl,/d"
  "held@@/^WRAP(FRESULT, f_stat,/d"
  "held@@/^WRAP(int, lfs2_dir_read,/d"
  "held@@/^WRAP(lfs2_ssize_t, lfs2_file_write,/d"
  "paths@memory@@unpatched"
  "cwd@memory paths rename@@unpatched"
  "plain_names@memory paths rename cwd@@unpatched"
  "rename@@s/^    const char \*path_new = MP_VFS_LFSx(join_path)(dir,/    const char *path_new = MP_VFS_LFSx(join_path)(CUR_DIR(self),/@vfs_lfsx.c"
  "cwd_volume@@s/cur->/MP_STATE_VM(vfs_cur)->/g@vfs.c"
  "mounts@@/ATOMIC_SECTION/d@vfs.c"
  "mounts@@/mp_uint_t atomic_state = /{N;s/^\(.*\)\n\(.*existing_mount = .*\)$/\2\n\1/}@vfs.c"
  "memory@@/^    const char \*path = MP_VFS_LFSx(make_path)/d;s/^    int ret = LFSx_API(file_opencfg)/    const char *path = MP_VFS_LFSx(make_path)(self, path_in);\n&/@vfs_lfsx_file.c"
)
for m in "${!mutants[@]}"; do
  IFS=@ read -r expect skip edit file <<<"${mutants[m]}"
  cp -f "$root/firmware/runtime/$guard" "$work/src/"
  chmod u+w "$work/src/$guard"
  cp "$work/extmod"/vfs*.c "$work/mp/extmod/"
  case $file in
    "") sed -i "$edit" "$work/src/$guard" ;;
    unpatched) patch -R -s -p1 --fuzz=0 --no-backup-if-mismatch -d "$work/mp" < "$shared" ;;
    *) sed -i "$edit" "$work/mp/extmod/$file" ;;
  esac
  if cmp -s "$root/firmware/runtime/$guard" "$work/src/$guard" && diff -rq "$work/extmod" "$work/mp/extmod" > "$work/diff"; then
    echo "FAIL mutant $((m + 1)) did not apply"; status=1; continue
  fi
  build
  rc=0
  run "$work/mutant.log" "$limit" "$skip" || rc=$?
  if [ "$rc" -ne 0 ] && [ "$(grep '^run ' "$work/mutant.log" | tail -n 1)" = "run $expect" ] \
    && [ "$rc" -ne 124 ] \
    && grep -q "^FAIL $expect\|^SUMMARY: \|runtime error: \|Assertion .* failed" "$work/mutant.log"; then
    echo "ok   mutant $((m + 1)) caught by: $expect ($took s)"
  else
    cat "$work/mutant.log"; echo "FAIL mutant $((m + 1)) (exit $rc)"; status=1
  fi
done

[ "$status" -eq 0 ] && echo "filesystem lock tests: ok"
exit "$status"
