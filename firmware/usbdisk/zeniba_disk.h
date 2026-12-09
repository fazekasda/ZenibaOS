// SPDX-License-Identifier: Apache-2.0
//
// Exclusive USB disk mode (task S05): who owns the public partition.
//
// The public FAT partition (zeniba_layout.h) has exactly one owner at a time:
//
//   ZD_FIRMWARE  the firmware. rp2.Flash may read and write it; S03 mounts
//                it at /system. USB disk mode refuses every block command
//                with NOT READY, MEDIUM NOT PRESENT (02/3A/00) and reports
//                no capacity. This is every boot's starting state, so a
//                cable plugged in during normal use only supplies power and
//                the REPL: the host sees an empty drive.
//   ZD_EXPORTED  the USB host. Reached only by zd_export() in a disk-mode
//                boot (double-tap RESET or zd_port_reboot_to_disk()) once
//                no FAT is mounted, both supervisor slots are free and the
//                radio is unpowered. rp2.Flash refuses any access that
//                touches the partition with -EBUSY.
//   ZD_EJECTED   nobody. The host ejected the drive; a normal boot follows
//                after ZD_EJECT_REBOOT_MS, long enough for the status of the
//                eject command to reach the host. Both sides are refused.
//
// The state only moves forward, FIRMWARE -> EXPORTED -> EJECTED, and only a
// reset returns it to FIRMWARE. So once the host owns the partition there
// is no path back to a firmware mount without a reboot, and no window in
// which both own it.
//
// Plain C with port hooks (zd_port_*), so the host tests run the same code.
// Call zd_export() and the MSC entry points from thread mode on core 0;
// zd_firmware_access() may run on either core.
#pragma once

#include <stdbool.h>
#include <stdint.h>

#include "zeniba_layout.h"

typedef enum {
    ZD_FIRMWARE = 0,
    ZD_EXPORTED = 1,
    ZD_EJECTED = 2,
} zd_state_t;

// zd_export() results. Each refusal leaves the state at ZD_FIRMWARE.
typedef enum {
    ZD_OK = 0,
    ZD_ENOTDISKBOOT = -1,  // this boot is not a disk-mode boot
    ZD_EMOUNTED = -2,      // a FAT filesystem is still mounted
    ZD_EGUESTS = -3,       // a supervisor slot is occupied
    ZD_ERADIO = -4,        // the radio is powered
    ZD_EEJECTED = -5,      // already ejected; a reboot is pending
} zd_status_t;

// Delay between the eject command and the reboot. The driver queues the
// eject's status right after the callback returns; the host collects it
// within a few frames.
#define ZD_EJECT_REBOOT_MS 250u

typedef struct {
    uint32_t exports;          // successful FIRMWARE -> EXPORTED transitions
    uint32_t export_refused;   // zd_export() refusals, any reason
    uint32_t last_refusal;     // the most recent refusal's zd_status_t, negated
    uint32_t firmware_refused; // firmware accesses refused while the host owned the partition
    uint32_t msc_reads;        // READ10 chunks served
    uint32_t msc_writes;       // WRITE10 chunks written and verified
    uint32_t msc_not_ready;    // block commands refused because the host does not own the disk
    uint32_t msc_range;        // block commands refused for their range or block size
    uint32_t msc_syncs;        // SYNCHRONIZE CACHE commands acknowledged
    uint32_t ejects;           // eject commands that started the reboot
} zd_stats_t;

// ---- ownership ----

zd_state_t zd_state(void);
// True once the host owns or has owned the partition in this boot.
bool zd_host_owns(void);
// The boot was entered as disk mode. Read through the port once and latched.
bool zd_disk_boot(void);
// FIRMWARE -> EXPORTED, or ZD_OK if already exported. Checks, in order:
// disk boot, no FAT mounted, guests idle, radio off. On success starts USB.
zd_status_t zd_export(void);
const char *zd_status_text(zd_status_t st);
// Whether firmware may read, write or erase [flash_offset, flash_offset +
// len) of flash (offsets from the start of flash). False, and counted, when
// the range overlaps the public partition while the host owns it.
bool zd_firmware_access(uint32_t flash_offset, uint32_t len);
void zd_get_stats(zd_stats_t *out);

// ---- port hooks ----

bool zd_port_disk_boot(void);       // powman's double-tap wake flag on the badge
bool zd_port_fat_mounted(void);     // any FAT filesystem in the VFS mount table
bool zd_port_guests_idle(void);     // both supervisor slots free
bool zd_port_radio_off(void);       // the CYW43 bus never brought up
void zd_port_usb_start(void);       // start the USB device stack if not running
void zd_port_reboot(uint32_t delay_ms);  // normal boot after delay_ms
void zd_port_reboot_to_disk(void);  // set the disk-boot flag and reset; does not return

// ---- for zeniba_disk_msc.c ----

// EXPORTED -> EJECTED and the delayed reboot; nothing in any other state.
void zd_note_eject(void);
zd_stats_t *zd_stats_mut(void);

// The host tests reset the module between cases.
void zd_reset_for_test(void);
