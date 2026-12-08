// SPDX-License-Identifier: Apache-2.0
//
// Block-device rules for the port code in front of the flash service (task
// S02): the range checks rp2.Flash applies to its constructor and to every
// read and write, the errno a refused write reports, and USB disk mode's
// READ10/WRITE10 decisions. The patched rp2_flash.c and msc_disk.c call
// these; the host tests drive the same code.
//
// Every bound is checked by subtraction from a size already known to be in
// range, so no sum or product can wrap.
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "zeniba_flash.h"

// rp2.Flash(start=, len=) inside a storage window of `total` bytes. -1 means
// "not given": start 0 and the rest of the window. Both must be whole
// sectors, the window non-empty and inside total.
static inline bool zf_bdev_window(uint32_t total, intptr_t start, intptr_t len, uint32_t *out_start,
    uint32_t *out_len) {
    if (start == -1) {
        start = 0;
    }
    if (start < 0 || (uintptr_t)start >= total || (uintptr_t)start % ZF_SECTOR_BYTES != 0) {
        return false;
    }
    uint32_t room = total - (uint32_t)start;
    if (len == -1) {
        len = (intptr_t)room;
    }
    if (len <= 0 || (uintptr_t)len > room || (uintptr_t)len % ZF_SECTOR_BYTES != 0) {
        return false;
    }
    *out_start = (uint32_t)start;
    *out_len = (uint32_t)len;
    return true;
}

// readblocks/writeblocks(block, buf[, extra]) on a device of `size` bytes:
// the byte offset of the access, if [offset, offset + len) lies inside it.
static inline bool zf_bdev_access(uint32_t size, intptr_t block, intptr_t extra, size_t len, uint32_t *out) {
    if (block < 0 || extra < 0 || (uintptr_t)block >= size / ZF_SECTOR_BYTES) {
        return false;
    }
    uint32_t offset = (uint32_t)block * ZF_SECTOR_BYTES;
    if ((uintptr_t)extra > size - offset) {
        return false;
    }
    offset += (uint32_t)extra;
    if (len > size - offset) {
        return false;
    }
    *out = offset;
    return true;
}

// The positive errno a block device reports for a service status: 22
// EINVAL, 16 EBUSY, 30 EROFS, 5 EIO. The values match MicroPython's
// mperrno.h; zeniba_flash_rp2.c checks them.
static inline int zf_errno(zf_status_t st) {
    switch (st) {
        case ZF_OK: return 0;
        case ZF_EINVAL:
        case ZF_ERANGE: return 22;
        case ZF_EBUSY: return 16;
        case ZF_EROFS: return 30;
        default: return 5;
    }
}

// ---- USB disk mode ----

typedef enum {
    ZF_SENSE_NONE = 0,
    ZF_SENSE_RANGE,        // ILLEGAL REQUEST, LBA out of range
    ZF_SENSE_READ_ERROR,   // MEDIUM ERROR, unrecovered read error
    ZF_SENSE_WRITE_ERROR,  // MEDIUM ERROR, write error
} zf_sense_t;

// TinyUSB calls WRITE10 again with the same arguments after a 0 (busy)
// return, so a refused write retries itself. A retry rewrites the whole
// buffer, which is idempotent, but each one may erase again: give up after
// this many consecutive busy returns within one command. The budget belongs
// to the command: zf_msc_new_command() starts a fresh one, and msc_disk.c
// calls it from tud_msc_new_command_cb(), which the S02 image's TinyUSB
// invokes for each valid CBW and on BOT and bus resets. A host that resets
// during a busy write and sends the same WRITE10 again gets the full budget.
#define ZF_MSC_BUSY_RETRIES 8u

typedef struct {
    uint32_t busy;         // consecutive busy returns in the current command
    uint32_t gave_up;      // requests failed after ZF_MSC_BUSY_RETRIES
    uint32_t retried_touched; // busy returns after the sector was already erased
} zf_msc_retry_t;

// The SCSI sense key, additional sense code and qualifier for a sense; all
// zero for ZF_SENSE_NONE. msc_disk.c passes them to tud_msc_set_sense(). The
// pinned TinyUSB replaced any sense a callback set with NOT READY, MEDIUM NOT
// PRESENT (02/3A/00) on a negative return; the S02 image patches it to keep
// the callback's sense (experiment/storage/c/tinyusb-msc-sense.patch).
void zf_msc_sense_codes(zf_sense_t sense, uint8_t *key, uint8_t *asc, uint8_t *ascq);

// READ10 over the public partition. Returns bufsize or -1 with *sense set.
int32_t zf_msc_read(uint32_t lba, uint32_t offset, void *buf, uint32_t bufsize, zf_sense_t *sense);

// A new command begins, or a reset ended the current one.
void zf_msc_new_command(zf_msc_retry_t *retry);

// WRITE10 over the public partition. Returns bufsize when written and
// verified, 0 for "busy, call again" (bounded per request), or -1 with
// *sense set. Never a partial count: after one, TinyUSB in the pinned tree
// calls back with the remaining data but the original LBA.
int32_t zf_msc_write(zf_msc_retry_t *retry, uint32_t lba, uint32_t offset, const void *buf, uint32_t bufsize,
    zf_sense_t *sense);
