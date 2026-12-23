// SPDX-License-Identifier: Apache-2.0
//
// The watchdog cover of the native network shutdown (netnative image only).
//
// A shutdown of the native network service that does not return leaves the
// badge frozen until RESET: core 0 sits in C code, so MicroPython never
// services USB again and the host sees the device die. The cover arms the
// RP2350 watchdog for ZNC_COVER_MS around every stretch that can stop the
// service, so such a hang reboots the badge instead. Three callers reach
// the stretch:
//
//   soft reset     zeniba_soft_reset_begin() (runtime patch): zo_shutdown,
//                  znl_reset, zns_vm_end, znb_reset, after core 1 stopped
//   Sleep, USB     Service.shutdown() from the shell's stop_guests()
//   VM end         zns_vm_end() itself, nested inside the soft reset cover
//
// The cover nests: an arm while armed only counts, and the outer disarm
// ends it. The last step entered is kept in watchdog scratch 0 and 1, which
// survive a watchdog reset. The SDK, the boot ROM (scratch 2 to 7) and the
// board code leave them alone, but a guest can use them through
// machine.mem_backup: the arm saves both words and the outer disarm puts
// them back. A hang overwrites them. On the next boot znc_boot() reads the
// record once and clears it; zeniba_netsvc.shutdown_hang() returns it for
// that boot. No better place exists: mem_backup opens powman's scratch to
// guests too, and SRAM kept across a reset would need its own section in
// the port's linker script, which this image leaves as it is.
//
// Another watchdog keeps its protection. If one was enabled when the cover
// arms (a guest's machine.WDT, or a pending watchdog_reboot()), the cover
// keeps that watchdog's deadline when it is the earlier one, and the disarm
// puts the remaining time back and leaves it enabled. The SDK's own reload
// value is not touched, so a later watchdog_update() feeds with the guest's
// period as before.
//
// Core 0 only. Nothing here blocks or allocates.

#ifndef ZENIBA_NET_COVER_H
#define ZENIBA_NET_COVER_H

#include <stdbool.h>
#include <stdint.h>

// The longest a covered shutdown may take before the watchdog resets the
// chip. With the radio up the stop path issues at most three radio ioctls:
// the leave (SET_DISASSOC), then RSSI and BSSID only when the last
// observation still reads UP and they are due, which they are after a leave.
// The MAC comes from cyw43_hal_get_mac() and the scan reset only drops the
// station netif, so neither issues one. The
// pinned cyw43-driver bounds each ioctl at 2 s: 1 s waiting for bus credit
// in cyw43_sdpcm_send_common() and 1 s (CYW43_IOCTL_TIMEOUT_US) for the
// reply in cyw43_do_ioctl(). 6 s is that bound; the rest is margin for the
// lwIP, Mbed TLS and table work around it. With the driver down
// (cyw43_poll NULL) the leave skips the driver (firmware/net/station.c), so
// a stop never runs cyw43_ensure_up()'s power-up and firmware download, and
// issues no ioctl. The RP2350 watchdog counts at most 0xffffff us, about
// 16.7 s.
#define ZNC_COVER_MS 12000u

#define ZNC_CALLER_SOFT_RESET 1u
#define ZNC_CALLER_SHUTDOWN 2u
#define ZNC_CALLER_VM_END 3u

// The steps, in the order the stretch runs them. The values are recorded in
// the watchdog scratch record; keep them stable.
#define ZNC_STEP_ARMED 1u          // armed, before the first step
#define ZNC_STEP_OPERATIONS 2u     // zo_shutdown
#define ZNC_STEP_NET_LIFE 3u       // znl_reset
#define ZNC_STEP_SETTINGS 4u       // zwn_attach(NULL)
#define ZNC_STEP_LEGACY 5u         // znlg_shutdown
#define ZNC_STEP_TRANSFERS 6u      // znx_xfer_shutdown
#define ZNC_STEP_TIME 7u           // zn_time_shutdown
#define ZNC_STEP_SCAN 8u           // zn_scansvc_reset
#define ZNC_STEP_LEAVE 9u          // station step, leave
#define ZNC_STEP_OBSERVE 10u       // last observation and publish
#define ZNC_STEP_SOCKETS 11u       // TCP, UDP and resolver resets
#define ZNC_STEP_HANDOVER 12u      // handover stop, facade unbind
#define ZNC_STEP_WIPE 13u          // configuration wipe, Mbed TLS frees
#define ZNC_STEP_SETTINGS_RESET 14u // zwn_reset
#define ZNC_STEP_VOLUME 15u        // zpv_detach
#define ZNC_STEP_ZNET 16u          // znb_reset
#define ZNC_STEP_TEST_STALL 17u    // the test-only stuck shutdown image
#define ZNC_STEPS 18u

void znc_arm(uint8_t caller);
void znc_step(uint8_t step);
void znc_disarm(void);
bool znc_armed(void);

// Reads the record a watchdog reset left, once per hardware boot, and clears
// it. Scratch 0 and 1 are cleared only when they hold a record of ours (its
// magic and check word); a guest's words stay. A record counts as a hang
// only when the watchdog's timer caused the reset (a power-on, brown-out,
// RUN pin or debugger reset clears REASON) and the SDK's non-reboot magic is
// still in scratch 4 (an intentional watchdog_reboot() or ROM reboot
// replaces it). powman's chip_reset is not read: the cover's reset leaves
// it showing the reset that started the boot chain. After a hang it
// also clears the double-tap flag, so the reboot reaches ZenibaOS and not
// USB disk mode. On the badge a constructor runs it before the board's
// powman_startup(); calling it again does nothing.
void znc_boot(void);

// The hang that znc_boot() found: false when there was none. earlier is
// true when another watchdog's deadline, shorter than the cover, was kept.
bool znc_report(uint8_t *caller, uint8_t *step, bool *earlier);
const char *znc_caller_name(uint8_t caller);
const char *znc_step_name(uint8_t step);

#ifdef ZNC_TEST_STUCK_SHUTDOWN
// Test-only image (tufty2350-netnative-test-stuck-shutdown): records
// ZNC_STEP_TEST_STALL and never returns, inside the cover.
void znc_test_stuck_shutdown(void);
#endif

#endif // ZENIBA_NET_COVER_H
