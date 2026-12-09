// SPDX-License-Identifier: Apache-2.0
//
// Ownership of the public partition for USB disk mode (task S05).
// zeniba_disk.h describes the states and the rules.

#include "zeniba_disk.h"

#include <string.h>

// Written on core 0 only, by zd_export() and the eject callback; read on
// either core by zd_firmware_access(). A 32-bit aligned store is atomic and
// the state only moves forward, so a reader sees either the old or the new
// value, and an access that saw FIRMWARE was started before the export,
// which checked that no FAT was mounted and both slots were free.
static volatile uint32_t state = ZD_FIRMWARE;
// -1: not read yet; 0 or 1 once latched.
static int8_t disk_boot = -1;
static zd_stats_t stats;

zd_state_t zd_state(void) {
    return (zd_state_t)state;
}

bool zd_host_owns(void) {
    return state != ZD_FIRMWARE;
}

bool zd_disk_boot(void) {
    if (disk_boot < 0) {
        disk_boot = zd_port_disk_boot() ? 1 : 0;
    }
    return disk_boot == 1;
}

static zd_status_t refuse(zd_status_t st) {
    stats.export_refused++;
    stats.last_refusal = (uint32_t)-st;
    return st;
}

zd_status_t zd_export(void) {
    if (state == ZD_EXPORTED) {
        return ZD_OK;
    }
    if (state == ZD_EJECTED) {
        return refuse(ZD_EEJECTED);
    }
    if (!zd_disk_boot()) {
        return refuse(ZD_ENOTDISKBOOT);
    }
    if (zd_port_fat_mounted()) {
        return refuse(ZD_EMOUNTED);
    }
    if (!zd_port_guests_idle()) {
        return refuse(ZD_EGUESTS);
    }
    if (!zd_port_radio_off()) {
        return refuse(ZD_ERADIO);
    }
    state = ZD_EXPORTED;
    stats.exports++;
    zd_port_usb_start();
    return ZD_OK;
}

const char *zd_status_text(zd_status_t st) {
    switch (st) {
        case ZD_OK: return "ok";
        case ZD_ENOTDISKBOOT: return "not a disk-mode boot";
        case ZD_EMOUNTED: return "a FAT filesystem is still mounted";
        case ZD_EGUESTS: return "a guest slot is occupied";
        case ZD_ERADIO: return "the radio is powered";
        case ZD_EEJECTED: return "the disk was ejected; restarting";
        default: return "unknown";
    }
}

bool zd_firmware_access(uint32_t flash_offset, uint32_t len) {
    if (state == ZD_FIRMWARE) {
        return true;
    }
    // Overlap of [flash_offset, flash_offset + len) with the public
    // partition, without forming a sum that could wrap.
    bool before = len <= ZF_PUBLIC_OFFSET && flash_offset <= ZF_PUBLIC_OFFSET - len;
    bool after = flash_offset >= ZF_PUBLIC_OFFSET + ZF_PUBLIC_BYTES;
    if (len != 0 && !before && !after) {
        stats.firmware_refused++;
        return false;
    }
    return true;
}

void zd_get_stats(zd_stats_t *out) {
    memcpy(out, &stats, sizeof(stats));
}

void zd_note_eject(void) {
    if (state == ZD_EXPORTED) {
        state = ZD_EJECTED;
        stats.ejects++;
        zd_port_reboot(ZD_EJECT_REBOOT_MS);
    }
}

zd_stats_t *zd_stats_mut(void) {
    return &stats;
}

void zd_reset_for_test(void) {
    state = ZD_FIRMWARE;
    disk_boot = -1;
    memset(&stats, 0, sizeof(stats));
}
