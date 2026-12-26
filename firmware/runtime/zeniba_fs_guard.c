// SPDX-License-Identifier: Apache-2.0
//
// One core at a time in FatFs and littlefs.
//
// Neither library is safe for two cores at once, and MicroPython's VFS adds no
// lock. Per volume the cores share the block device's argument arrays
// (extmod/vfs_blockdev.c), FatFs's one sector window, and its long name buffer,
// which lies on the stack of the core that is in the call. So a launcher that
// opened an app's icon while the worker loaded a module gave the worker a wrong
// block or a wrong name, and could write into the worker's stack.
//
// The native images link every call into the two libraries through here
// (--wrap). experiment/netnative/fs_guard.py checks that no other code reaches
// them. The V1 image links its sources without this file.
//
//   * Order: the loader's files lock, then this lock, then the flash service.
//     The badge's own block devices take no files lock under it. They wait for
//     the other core only in the flash service, which parks a core that waits
//     here: the wait leaves interrupts as they are. An app's block device in
//     Python that imports a module takes the files lock in the wrong order, and
//     both cores can then wait for ever.
//   * Recursive: FatFs calls disk_ioctl(), and a block device in Python may use
//     another volume.
//   * On core 0 the scheduler stays locked during the call, as in
//     zeniba_files_guard.c. No callback runs in the middle of a call, and a VM
//     abort (K16) waits for the end of it. TinyUSB's task is such a callback, so
//     the USB console and Ctrl-C wait too. Core 1 runs no scheduled work.
//   * Only an app's own block device in Python can keep the lock for long. Core 0
//     waits inside a span of K16 (zeniba_stuck_rp2.h), so HOME held for 10 s and
//     released reboots the badge from the shell too.
//   * An exception from a block device in Python leaves through the jump
//     callback, which releases the lock.
//
// One call is atomic, not a sequence of calls. What the cores share above the
// calls has its own fix in MicroPython (patches/fs-shared-path.patch).
//
// Not for interrupt handlers, and not with interrupts disabled:
// machine.disable_irq() holds the port's atomic mutex, which the core in the
// call may need before it can end. So a core with its interrupts disabled does
// not wait: the call raises OSError(EBUSY) and has done nothing. An error code
// would be ignored in too many places above. The calls
// marked WAITS wait all the same, because what calls them cannot take an error.
// docs/file-access.md has the cases.

#include "py/mperrno.h"
#include "py/mpthread.h"
#include "py/nlr.h"
#include "py/runtime.h"
#include "hardware/sync.h"
#include "pico/multicore.h"

#include "extmod/vfs_fat.h"
#include "lib/littlefs/lfs2.h"
#include "lib/oofatfs/diskio.h"
#include "zeniba_stuck_rp2.h"

static mp_thread_recursive_mutex_t fs_mutex;

// The boot filesystem mounts before any module's init, so before main().
static void __attribute__((constructor)) fs_guard_init(void) {
    mp_thread_recursive_mutex_init(&fs_mutex);
}

static void fs_leave(void *node) {
    (void)node;
    mp_thread_recursive_mutex_unlock(&fs_mutex);
    if (get_core_num() == 0) {
        mp_sched_unlock();
    }
}

static bool interrupts_disabled(void) {
    uint32_t state = save_and_disable_interrupts();
    restore_interrupts(state);
    return state != 0;
}

// The last word of a WRAP line: what a call does that would have to wait with
// interrupts disabled. Anything else is the value that it returns.
#define RAISES (1)
#define WAITS (2)

static bool fs_enter(nlr_jump_callback_node_t *node, int busy) {
    if (get_core_num() == 0) {
        mp_sched_lock();
    }
    if (!mp_thread_recursive_mutex_lock(&fs_mutex, 0)) {
        if (busy != WAITS && interrupts_disabled()) {
            if (get_core_num() == 0) {
                mp_sched_unlock();
            }
            if (busy == RAISES) {
                mp_raise_OSError(MP_EBUSY);
            }
            return false;
        }
        if (get_core_num() == 0) {
            zsr_enter();
        }
        mp_thread_recursive_mutex_lock(&fs_mutex, 1);
        if (get_core_num() == 0) {
            (void)zsr_leave();
        }
    }
    nlr_push_jump_callback(node, fs_leave);
    return true;
}

// default.nix reads the names of the wrapped functions from these lines.
#define WRAP(ret, name, params, args, busy) \
    ret __real_##name params; \
    ret __wrap_##name params; \
    ret __wrap_##name params { \
        nlr_jump_callback_node_t node; \
        if (!fs_enter(&node, busy)) { \
            return (ret)(busy); \
        } \
        ret r = __real_##name args; \
        nlr_pop_jump_callback(true); \
        return r; \
    }

WRAP(FRESULT, f_open, (FATFS *fs, FIL *fp, const TCHAR *path, BYTE mode), (fs, fp, path, mode), RAISES)
// FatFs leaves the file open after an error, but a finaliser cannot try again:
// its error goes nowhere, and the last data would be lost.
WRAP(FRESULT, f_close, (FIL *fp), (fp), WAITS)
WRAP(FRESULT, f_read, (FIL *fp, void *buf, UINT len, UINT *done), (fp, buf, len, done), RAISES)
WRAP(FRESULT, f_write, (FIL *fp, const void *buf, UINT len, UINT *done), (fp, buf, len, done), RAISES)
WRAP(FRESULT, f_lseek, (FIL *fp, FSIZE_t ofs), (fp, ofs), RAISES)
WRAP(FRESULT, f_sync, (FIL *fp), (fp), RAISES)
WRAP(FRESULT, f_opendir, (FATFS *fs, FF_DIR *dir, const TCHAR *path), (fs, dir, path), RAISES)
WRAP(FRESULT, f_closedir, (FF_DIR *dir), (dir), RAISES)
WRAP(FRESULT, f_readdir, (FF_DIR *dir, FILINFO *info), (dir, info), RAISES)
WRAP(FRESULT, f_mkdir, (FATFS *fs, const TCHAR *path), (fs, path), RAISES)
WRAP(FRESULT, f_unlink, (FATFS *fs, const TCHAR *path), (fs, path), RAISES)
WRAP(FRESULT, f_rename, (FATFS *fs, const TCHAR *from, const TCHAR *to), (fs, from, to), RAISES)
WRAP(FRESULT, f_stat, (FATFS *fs, const TCHAR *path, FILINFO *info), (fs, path, info), RAISES)
WRAP(FRESULT, f_chdir, (FATFS *fs, const TCHAR *path), (fs, path), RAISES)
WRAP(FRESULT, f_getcwd, (FATFS *fs, TCHAR *buf, UINT len), (fs, buf, len), RAISES)
WRAP(FRESULT, f_getfree, (FATFS *fs, DWORD *clusters), (fs, clusters), RAISES)
WRAP(FRESULT, f_setlabel, (FATFS *fs, const TCHAR *label), (fs, label), RAISES)
WRAP(FRESULT, f_mount, (FATFS *fs), (fs), RAISES)
WRAP(FRESULT, f_mkfs, (FATFS *fs, BYTE opt, DWORD au, void *work, UINT len), (fs, opt, au, work, len), RAISES)
// os.sync() calls the disk layer past FatFs.
WRAP(DRESULT, disk_ioctl, (void *drv, BYTE cmd, void *buf), (drv, cmd, buf), RAISES)

WRAP(int, lfs2_format, (lfs2_t *lfs, const struct lfs2_config *cfg), (lfs, cfg), RAISES)
// mount() takes an error here for another file system, and may then format it.
WRAP(int, lfs2_mount, (lfs2_t *lfs, const struct lfs2_config *cfg), (lfs, cfg), WAITS)
// The volume is out of the mount table already.
WRAP(int, lfs2_unmount, (lfs2_t *lfs), (lfs), WAITS)
WRAP(int, lfs2_remove, (lfs2_t *lfs, const char *path), (lfs, path), RAISES)
WRAP(int, lfs2_rename, (lfs2_t *lfs, const char *from, const char *to), (lfs, from, to), RAISES)
WRAP(int, lfs2_stat, (lfs2_t *lfs, const char *path, struct lfs2_info *info), (lfs, path, info), RAISES)
WRAP(lfs2_ssize_t, lfs2_getattr, (lfs2_t *lfs, const char *path, uint8_t type, void *buf, lfs2_size_t len), (lfs, path, type, buf, len), RAISES)
// An exception would leave a file object that its finaliser closes.
WRAP(int, lfs2_file_opencfg, (lfs2_t *lfs, lfs2_file_t *file, const char *path, int flags, const struct lfs2_file_config *cfg), (lfs, file, path, flags, cfg), -MP_EBUSY)
// littlefs keeps a pointer to the object until this call. The same for a listing.
WRAP(int, lfs2_file_close, (lfs2_t *lfs, lfs2_file_t *file), (lfs, file), WAITS)
WRAP(int, lfs2_file_sync, (lfs2_t *lfs, lfs2_file_t *file), (lfs, file), RAISES)
WRAP(lfs2_ssize_t, lfs2_file_read, (lfs2_t *lfs, lfs2_file_t *file, void *buf, lfs2_size_t len), (lfs, file, buf, len), RAISES)
WRAP(lfs2_ssize_t, lfs2_file_write, (lfs2_t *lfs, lfs2_file_t *file, const void *buf, lfs2_size_t len), (lfs, file, buf, len), RAISES)
WRAP(lfs2_soff_t, lfs2_file_seek, (lfs2_t *lfs, lfs2_file_t *file, lfs2_soff_t ofs, int whence), (lfs, file, ofs, whence), RAISES)
// The second half of seek(), which has moved the position.
WRAP(lfs2_soff_t, lfs2_file_tell, (lfs2_t *lfs, lfs2_file_t *file), (lfs, file), WAITS)
WRAP(int, lfs2_mkdir, (lfs2_t *lfs, const char *path), (lfs, path), RAISES)
WRAP(int, lfs2_dir_open, (lfs2_t *lfs, lfs2_dir_t *dir, const char *path), (lfs, dir, path), RAISES)
WRAP(int, lfs2_dir_close, (lfs2_t *lfs, lfs2_dir_t *dir), (lfs, dir), WAITS)
WRAP(int, lfs2_dir_read, (lfs2_t *lfs, lfs2_dir_t *dir, struct lfs2_info *info), (lfs, dir, info), RAISES)
WRAP(int, lfs2_fs_traverse, (lfs2_t *lfs, int (*cb)(void *, lfs2_block_t), void *data), (lfs, cb, data), RAISES)
