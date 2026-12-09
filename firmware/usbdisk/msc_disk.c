/*
 * The MIT License (MIT)
 *
 * Copyright (c) 2020-2021 Damien P. George
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in
 * all copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
 * THE SOFTWARE.
 */

// ZenibaOS S05: replaces ports/rp2/msc_disk.c of the S02 image (the vendor
// file with the S02 flash-service routing). The vendor inquiry strings,
// rp2.is_msc_busy() and the S02 block rules (zeniba_blockdev.c) are kept.
// What changes is who may use the disk: every callback asks zeniba_disk.c,
// which serves blocks only while the host owns the public partition
// (ZD_EXPORTED). Before the export, in every normal boot and after an eject,
// the unit reports MEDIUM NOT PRESENT and no capacity, and refuses READ10 and
// WRITE10 before any data moves. The S05 TinyUSB patch adds
// tud_msc_rdwr10_check_cb(), which checks a whole READ10/WRITE10 range before
// its data stage, so a command that straddles the last block moves nothing.
//
// The host tests (firmware/usbdisk/tests) compile this file unchanged with
// ZD_HOST defined, against the pinned TinyUSB class driver.

#include "tusb.h"
#if CFG_TUD_MSC

#include <string.h>

#include "zeniba_blockdev.h"
#include "zeniba_disk.h"

#ifndef ZD_HOST
#include "mpconfigboard.h"
#include "pico/stdlib.h"
#endif

// This implementation does Not support Flash sector caching.
#if defined(MICROPY_FATFS_MAX_SS) && MICROPY_FATFS_MAX_SS != ZF_SECTOR_BYTES
#error MICROPY_FATFS_MAX_SS must be the same size as FLASH_SECTOR_SIZE
#endif

#define BLOCK_SIZE          (ZF_SECTOR_BYTES)
#define BLOCK_COUNT         (ZF_PUBLIC_BYTES / BLOCK_SIZE)

#ifndef MICROPY_HW_USB_MSC_INQUIRY_VENDOR_STRING
#define MICROPY_HW_USB_MSC_INQUIRY_VENDOR_STRING "MicroPy"
#endif
#ifndef MICROPY_HW_USB_MSC_INQUIRY_PRODUCT_STRING
#define MICROPY_HW_USB_MSC_INQUIRY_PRODUCT_STRING "Mass Storage"
#endif
#ifndef MICROPY_HW_USB_MSC_INQUIRY_REVISION_STRING
#define MICROPY_HW_USB_MSC_INQUIRY_REVISION_STRING "1.00"
#endif

#define SCSI_SYNCHRONIZE_CACHE_10 0x35
#define SCSI_SYNCHRONIZE_CACHE_16 0x91

// The S02 per-command busy budget (zeniba_blockdev.h).
zf_msc_retry_t zeniba_msc_retry;

static bool sense(uint8_t lun, uint8_t key, uint8_t asc, uint8_t ascq) {
    tud_msc_set_sense(lun, key, asc, ascq);
    return false;
}

// NOT READY, MEDIUM NOT PRESENT: the host does not own the disk.
static bool not_ready(uint8_t lun) {
    zd_stats_mut()->msc_not_ready++;
    return sense(lun, SCSI_SENSE_NOT_READY, 0x3a, 0x00);
}

static bool exported(void) {
    return zd_state() == ZD_EXPORTED;
}

static void zf_sense(uint8_t lun, zf_sense_t s) {
    uint8_t key, asc, ascq;
    zf_msc_sense_codes(s, &key, &asc, &ascq);
    if (key != 0) {
        tud_msc_set_sense(lun, key, asc, ascq);
    }
}

// The busy-retry budget belongs to one command: the S02 TinyUSB patch calls
// this for each new CBW and on BOT and bus resets.
void tud_msc_new_command_cb(void) {
    zf_msc_new_command(&zeniba_msc_retry);
}

#ifndef ZD_HOST
#define WRITE_BUSY_STATUS_TIMEOUT 1000000llu

static absolute_time_t last_write = 0;

// rp2.is_msc_busy(): a write in the last second. modrp2.c calls it.
bool rp2_tud_is_msc_busy() {
    if (last_write == 0) {
        return false;
    }
    return absolute_time_diff_us(last_write, get_absolute_time()) < WRITE_BUSY_STATUS_TIMEOUT;
}

static void note_write(void) {
    last_write = get_absolute_time();
}
#else
static void note_write(void) {
}
#endif

// Invoked when received SCSI_CMD_INQUIRY
// Application fill vendor id, product id and revision with string up to 8, 16, 4 characters respectively
void tud_msc_inquiry_cb(uint8_t lun, uint8_t vendor_id[8], uint8_t product_id[16], uint8_t product_rev[4]) {
    (void)lun;
    memcpy(vendor_id, MICROPY_HW_USB_MSC_INQUIRY_VENDOR_STRING, TU_MIN(strlen(MICROPY_HW_USB_MSC_INQUIRY_VENDOR_STRING), 8));
    memcpy(product_id, MICROPY_HW_USB_MSC_INQUIRY_PRODUCT_STRING, TU_MIN(strlen(MICROPY_HW_USB_MSC_INQUIRY_PRODUCT_STRING), 16));
    memcpy(product_rev, MICROPY_HW_USB_MSC_INQUIRY_REVISION_STRING, TU_MIN(strlen(MICROPY_HW_USB_MSC_INQUIRY_REVISION_STRING), 4));
}

// TEST UNIT READY: ready only while the host owns the disk.
bool tud_msc_test_unit_ready_cb(uint8_t lun) {
    return exported() ? true : not_ready(lun);
}

// READ CAPACITY and READ FORMAT CAPACITY. No capacity while the host does
// not own the disk: the driver then answers NOT READY.
void tud_msc_capacity_cb(uint8_t lun, uint32_t *block_count, uint16_t *block_size) {
    *block_size = BLOCK_SIZE;
    *block_count = exported() ? BLOCK_COUNT : 0;
    if (!exported()) {
        not_ready(lun);
    }
}

// The whole READ10/WRITE10 before any data moves (S05 TinyUSB patch). A
// command that starts inside the disk and runs past its end would otherwise
// write its first blocks and fail only at the first block outside. The
// driver derives its block size as a 16-bit quotient of the transfer length,
// so the length itself is checked: exactly `blocks` 4 KiB blocks.
bool tud_msc_rdwr10_check_cb(uint8_t lun, bool write, uint32_t lba, uint16_t blocks, uint32_t total_bytes) {
    (void)write;
    if (!exported()) {
        return not_ready(lun);
    }
    if (blocks == 0 || total_bytes != (uint32_t)blocks * BLOCK_SIZE) {
        // ILLEGAL REQUEST, INVALID FIELD IN CDB: the host's transfer length
        // does not match the 4 KiB blocks READ CAPACITY reported.
        zd_stats_mut()->msc_range++;
        return sense(lun, SCSI_SENSE_ILLEGAL_REQUEST, 0x24, 0x00);
    }
    if (lba >= BLOCK_COUNT || blocks > BLOCK_COUNT - lba) {
        // ILLEGAL REQUEST, LOGICAL BLOCK ADDRESS OUT OF RANGE
        zd_stats_mut()->msc_range++;
        return sense(lun, SCSI_SENSE_ILLEGAL_REQUEST, 0x21, 0x00);
    }
    return true;
}

// START STOP UNIT. An eject (LoEj with Start clear) while the host owns the
// disk ends disk mode: the state becomes ZD_EJECTED, so nothing more is read
// or written, and the badge restarts normally after ZD_EJECT_REBOOT_MS, once
// this command's status has gone out. Every write before it was verified on
// flash when its status was sent, so there is nothing left to flush.
bool tud_msc_start_stop_cb(uint8_t lun, uint8_t power_condition, bool start, bool load_eject) {
    (void)lun, (void)power_condition;
    if (load_eject && !start) {
        zd_note_eject();
    }
    return true;
}

// Callback invoked when received READ10 command.
// Copy disk's data to buffer (up to bufsize) and return number of copied bytes.
int32_t tud_msc_read10_cb(uint8_t lun, uint32_t lba, uint32_t offset, void *buffer, uint32_t bufsize) {
    if (!exported()) {
        not_ready(lun);
        return -1;
    }
    zf_sense_t s;
    int32_t ret = zf_msc_read(lba, offset, buffer, bufsize, &s);
    zf_sense(lun, s);
    if (ret > 0) {
        zd_stats_mut()->msc_reads++;
    }
    return ret;
}

// Callback invoked when received WRITE10 command.
// bufsize, 0 (busy: TinyUSB calls again with the same arguments, a bounded
// number of times) or -1. Never a partial count. A returned count means the
// sectors were erased, programmed and read back (zf_write_ex).
int32_t tud_msc_write10_cb(uint8_t lun, uint32_t lba, uint32_t offset, uint8_t *buffer, uint32_t bufsize) {
    if (!exported()) {
        not_ready(lun);
        return -1;
    }
    note_write();
    zf_sense_t s;
    int32_t ret = zf_msc_write(&zeniba_msc_retry, lba, offset, buffer, bufsize, &s);
    zf_sense(lun, s);
    if (ret > 0) {
        zd_stats_mut()->msc_writes++;
    }
    return ret;
}

// Commands outside the driver's built-in list. The device has no write cache
// (MODE SENSE reports no caching page, and every WRITE10 completes only after
// its sectors read back), so SYNCHRONIZE CACHE has nothing to do and passes
// while the host owns the disk.
int32_t tud_msc_scsi_cb(uint8_t lun, uint8_t const scsi_cmd[16], void *buffer, uint16_t bufsize) {
    (void)buffer, (void)bufsize;
    switch (scsi_cmd[0]) {
        case SCSI_SYNCHRONIZE_CACHE_10:
        case SCSI_SYNCHRONIZE_CACHE_16:
            if (!exported()) {
                not_ready(lun);
                return -1;
            }
            zd_stats_mut()->msc_syncs++;
            return 0;
        default:
            // Set Sense = Invalid Command Operation
            tud_msc_set_sense(lun, SCSI_SENSE_ILLEGAL_REQUEST, 0x20, 0x00);
            // negative means error -> tinyusb could stall and/or response with failed status
            return -1;
    }
}

#endif
