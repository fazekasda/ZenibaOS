// SPDX-License-Identifier: Apache-2.0
//
// USB disk mode over the public partition (task S02). zeniba_blockdev.h
// describes the contract; msc_disk.c's callbacks call these and translate
// the sense codes for TinyUSB.

#include "zeniba_blockdev.h"

#define MSC_BLOCKS (ZF_PUBLIC_BYTES / ZF_SECTOR_BYTES)

// [lba * block + offset, + size) inside the disk, starting on a block.
static bool msc_range(uint32_t lba, uint32_t offset, uint32_t size, uint32_t *addr) {
    if (lba >= MSC_BLOCKS || offset % ZF_SECTOR_BYTES != 0 || size == 0 || size % ZF_SECTOR_BYTES != 0) {
        return false;
    }
    return zf_bdev_access(ZF_PUBLIC_BYTES, (intptr_t)lba, (intptr_t)offset, size, addr);
}

void zf_msc_sense_codes(zf_sense_t sense, uint8_t *key, uint8_t *asc, uint8_t *ascq) {
    switch (sense) {
        case ZF_SENSE_RANGE:          // ILLEGAL REQUEST, LOGICAL BLOCK ADDRESS OUT OF RANGE
            *key = 0x05, *asc = 0x21, *ascq = 0x00;
            return;
        case ZF_SENSE_READ_ERROR:     // MEDIUM ERROR, UNRECOVERED READ ERROR
            *key = 0x03, *asc = 0x11, *ascq = 0x00;
            return;
        case ZF_SENSE_WRITE_ERROR:    // MEDIUM ERROR, WRITE ERROR
            *key = 0x03, *asc = 0x0c, *ascq = 0x00;
            return;
        default:
            *key = 0, *asc = 0, *ascq = 0;
            return;
    }
}

int32_t zf_msc_read(uint32_t lba, uint32_t offset, void *buf, uint32_t bufsize, zf_sense_t *sense) {
    uint32_t addr;
    if (!msc_range(lba, offset, bufsize, &addr)) {
        *sense = ZF_SENSE_RANGE;
        return -1;
    }
    if (zf_read(ZF_PART_PUBLIC, addr, buf, bufsize) != ZF_OK) {
        *sense = ZF_SENSE_READ_ERROR;
        return -1;
    }
    *sense = ZF_SENSE_NONE;
    return (int32_t)bufsize;
}

int32_t zf_msc_write(zf_msc_retry_t *r, uint32_t lba, uint32_t offset, const void *buf, uint32_t bufsize,
    zf_sense_t *sense) {
    uint32_t addr;
    if (!msc_range(lba, offset, bufsize, &addr)) {
        *sense = ZF_SENSE_RANGE;
        r->busy = 0;
        return -1;
    }
    if (r->busy != 0 && (r->lba != lba || r->offset != offset)) {
        r->busy = 0;
    }
    uint32_t done = 0;
    bool touched = false;
    zf_status_t st = zf_write_ex(ZF_PART_PUBLIC, addr, buf, bufsize, &done, &touched);
    if (st == ZF_OK) {
        r->busy = 0;
        *sense = ZF_SENSE_NONE;
        return (int32_t)bufsize;
    }
    if (st == ZF_EBUSY && r->busy + 1 < ZF_MSC_BUSY_RETRIES) {
        // Nothing, or whole sectors and part of one, were written. The
        // retry rewrites the whole buffer.
        r->lba = lba;
        r->offset = offset;
        r->busy++;
        if (touched) {
            r->retried_touched++;
        }
        *sense = ZF_SENSE_NONE;
        return 0;
    }
    if (st == ZF_EBUSY) {
        r->gave_up++;
    }
    r->busy = 0;
    *sense = ZF_SENSE_WRITE_ERROR;
    return -1;
}
