// SPDX-License-Identifier: Apache-2.0
//
// Internal header of the profile storage adapter (network plan row N18).
// Only firmware/net and its host tests include it. It is not part of the
// network ABI in net_abi.h.
//
// The adapter reads and writes the two Wi-Fi profile files of the public
// volume through the MicroPython VFS that is already mounted:
//
//   ZPV_FILE  /system/wifi.json   the saved record
//   ZPV_TMP   /system/wifi.new    the next record, renamed over ZPV_FILE
//
// Callers name a file by this enum, never by a path, so the adapter cannot
// touch any other file or the private volume.
//
// Ownership. The volume owner (the code that mounts and releases the public
// FAT, V1 zeniba_volumes) calls zpv_attach() with the VFS object right after
// it mounts that object at ZPV_ROOT, and zpv_detach() right before it
// unmounts it, for example to release the volume for USB disk mode. Both
// advance the mount generation. Each operation checks that the generation
// is still the one its transaction began under and that ZPV_ROOT still holds
// the attached object. The object is kept as a GC root while attached, so its
// address cannot be reused by another object.
//
// Transactions. zpv_begin() takes the only transaction slot and records the
// generation. One transaction is a whole profile read or save; N19 builds the
// recovery and commit sequence from these calls. The adapter holds no lock
// of its own during a VFS call: the owner and the adapter run in thread mode on the
// same core, which is the exclusion the volume owner already relies on. Each
// read, write and rename does hold the lock of zpv_port_lock().
//
// Names. The adapter passes the VFS object volume-absolute names
// ("/wifi.json", "/wifi.new"), so the volume's current directory never
// changes which file a call touches.
//
// Soft reset. The attached object is a GC root in MP_STATE_VM. The owner
// (N45, the quiesce and soft-reset path) must call zpv_detach() before a
// soft reset; nothing here clears the root on its own.
//
// Errors. Every call returns a zpv_result_t. VFS exceptions are caught here
// and never reach the caller. The OSError number of the last failure, if
// any, is kept in the transaction for diagnostics; it never carries a path,
// a name or file content.
//
// Files. Each read or write opens the file, does its I/O and closes it
// exactly once before it returns. When close() fails the file object is
// dropped and never closed again. With the S06 FAT patch
// (experiment/netconfig/c/vfs-fat-close-invalidates.patch) the failed close
// already marked the file closed, so its finaliser, a later collection or the
// soft-reset sweep does no I/O, even after the volume was released, edited
// by a USB host and mounted again.

#ifndef ZENIBA_NET_PROFILE_VFS_H
#define ZENIBA_NET_PROFILE_VFS_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "py/obj.h"

// The mount point the owner must use.
#define ZPV_ROOT "/system"

typedef enum {
    ZPV_FILE = 0, // wifi.json
    ZPV_TMP = 1,  // wifi.new
} zpv_name_t;

typedef enum {
    ZPV_OK = 0,
    ZPV_ENOENT = 1, // the file does not exist
    ZPV_EIO = 2,    // a VFS call failed, or a write was short
    ZPV_ENODEV = 3, // no attached volume, or ZPV_ROOT holds another object
    ZPV_ESTALE = 4, // the volume was detached or reattached since begin
    ZPV_EBUSY = 5,  // another transaction is open
    ZPV_ENOMEM = 6, // MicroPython could not allocate
    ZPV_EINVAL = 7, // bad name, buffer or transaction
} zpv_result_t;

typedef struct {
    uint32_t generation; // mount generation at begin; 0 when not open
    int last_errno;      // OSError number of the last failure, or 0
    uint8_t open;        // 1 between begin and end
} zpv_txn_t;

// Volume owner. zpv_attach() returns ZPV_EINVAL if vfs is not a VFS object
// with the methods the adapter calls (open, rename). Attaching while
// attached replaces the object and advances the generation.
zpv_result_t zpv_attach(mp_obj_t vfs);
void zpv_detach(void);
uint32_t zpv_generation(void);
int zpv_attached(void);

// Transactions. begin fails with ZPV_ENODEV when nothing is attached and
// ZPV_EBUSY while another transaction is open. end is safe on a closed
// transaction and always frees the slot.
zpv_result_t zpv_begin(zpv_txn_t *t);
void zpv_end(zpv_txn_t *t);

// The volume has no lock of its own, and another core may read it: core 1
// loads package modules and assets under the loader's files lock. zpv_read(),
// zpv_write() and zpv_rename() run between these two calls. The network
// service provides them; the weak ones of profile_vfs.c, for a build without
// it, do nothing. Lock order: the transfer or Settings lock first, then this
// one, then the GC. Nobody may take either of the first two while holding it.
// lock() says whether it locked, and unlock() takes that answer.
bool zpv_port_lock(void);
void zpv_port_unlock(bool locked);

// Nonzero while a transaction is open (between a successful zpv_begin and its
// zpv_end). A read for the radio's busy probe (N89): it takes no lock and
// changes nothing, and a caller must not treat it as a reservation.
int zpv_writing(void);

// Reads at most cap bytes from the start of the file into buf and stores
// the count in *len. V1 _read makes one read(cap) call; a FAT read returns
// short only at the end of the file, so the loop gives the same bytes. When
// a read fails and the close fails too, the read error is the result. Short reads are repeated until cap bytes are read or
// the file ends. A file longer than cap is read to cap bytes: the caller
// passes one byte more than its limit to see an oversized file.
zpv_result_t zpv_read(zpv_txn_t *t, zpv_name_t name, uint8_t *buf, size_t cap, size_t *len);

// Creates or truncates the file, writes len bytes, flushes and closes it.
// Returns ZPV_OK only after close() returned.
//
// Differences from V1 zeniba_wifi._write, which runs the same steps in a
// `with` block:
// - A count other than len is ZPV_EIO, as in V1. V1 also accepts None from
//   write(); here None is ZPV_EIO, since a FAT file never returns it.
// - When write or flush fails and the close then fails too, V1's `with`
//   block raises the close error, chained over the first one. Here the
//   first failure is the result and its errno is kept; the close error is
//   dropped. Either way the call fails and the file is closed once.
// - When only the close fails, both report the close error.
zpv_result_t zpv_write(zpv_txn_t *t, zpv_name_t name, const uint8_t *data, size_t len);

// Renames from over to. The FAT driver removes an existing target first.
zpv_result_t zpv_rename(zpv_txn_t *t, zpv_name_t from, zpv_name_t to);

#endif
