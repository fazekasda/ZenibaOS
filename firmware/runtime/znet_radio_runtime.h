// SPDX-License-Identifier: Apache-2.0
//
// The runtime binding of the zrb_* seams of znet_radio_board.h (plan row N88):
// the serial lock, the calling core, the clock, the VM epoch, the CYW43 handle,
// the country, the busy probe, the saved selection, and the access point's DHCP
// server. Defined in znet_radio_runtime.c. The core-0 dispatch of the service
// table is znet_radio_dispatch.h.
//
// Boot order, on core 0 and once:
//   znr_radio_runtime_init();     claims the locks; before the board
//   znr_radio_board_start();      binds the adapter to the board ports
//   znr_bind(znr_radio_dispatch_table(), NULL);   the table the guests call
// The image does not call these yet: the dependent row (feature enablement and
// budgets) wires them into the core 0 loop and the Settings binding.
//
// Saved selection. The Settings binding hands the saved network to the radio
// with znr_radio_runtime_save_selection() and forgets it with
// znr_radio_runtime_forget_selection(). The record holds one SSID and one key,
// within the bounds of znet_radio_board.h. Replacing or forgetting it wipes the
// old bytes. Nothing here logs the record.
//
// Settings busy bits. TRIAL and WRITING (the Settings state the radio rules
// need) come from the Settings binding through
// znr_radio_runtime_bind_settings(). Until it is bound they are reported as
// set, so a switch is refused rather than run under an unknown Settings state.
//
// Settings lock contract. The busy callback runs inside an adapter entry, with
// the serial lock held and the saved-selection lock not held. It must take no
// lock of this binding and must not call back into the radio. Settings calls
// that change the saved record (znr_radio_runtime_save_selection and
// _forget_selection) take only the saved-selection lock, never the serial lock,
// so they may run on core 1 and wait at most one short critical section.
//
// Before init. znr_radio_runtime_init() is the first call. Until it has run,
// zrb_ready() reports false, and every adapter entry refuses: the board start
// (znr_radio_board_start) returns INVAL, and the core 0 dispatch serves a call
// as INVAL without reaching the adapter table. So no adapter entry reaches the
// serial lock early. The save, forget, probe and saved-selection calls are
// guarded as described above. zrb_serial_lock() and zrb_serial_unlock() are
// paired by a record of whether the lock was taken: before init a pair takes
// and releases nothing, and an unpaired unlock releases nothing.
//
// DHCP ownership. Two AP DHCP servers must never bind port 67 together. Two
// separate things are involved, and they are not the same:
//  - The N50 baseline is the driver-owned AP-only server: the patch
//    experiment/netnative/patches/n50-ap-dhcp-server.patch on the pinned netutils
//    server. Only the CTF images apply it. The pinned CYW43 driver's own AP bring-up
//    starts the stock netutils server when CYW43_NETUTILS is 1. That stock start
//    is the baseline an image has today.
//  - N88 is the runtime-owned experimental integration: zrb_dhcp_start() and
//    zrb_dhcp_stop() call the N50 server API from the runtime. Only the CTF
//    images link it (CTF12). An image that uses it must turn the driver's stock start off
//    first. The runtime refuses to compile with CYW43_NETUTILS=1 unless
//    ZRB_STOCK_AP_DHCP_OFF is also defined (run.sh checks the refusal). Defining
//    that macro is a claim that the stock start is removed, and the image audit
//    (item 1 below) is what checks it.
//
// Integration acceptance (required before the dependent row links this file):
//  1. Image audit: the driver's AP path starts no DHCP server of its own, shown
//     on a hotspot start (one listener on port 67, the N50 instance).
//  2. Core 0 loop calls znr_radio_dispatch_poll() at least every service step,
//     and no core 1 call is answered only by the timeout.
//  3. The post-TAKEN wait (znet_radio_dispatch.h) is shown bounded on hardware.
//  4. Void lifecycle calls (reset, owner stop, force stop) on shutdown, Sleep
//     and USB handoff either run from core 0 directly or check void_timeouts.
//  5. Settings binding attaches its busy callback under the contract above.
//  6. Image budgets (RAM and flash) and the image audit are updated by the
//     dependent row; none of that is in this slice.
// Boot order: znr_radio_runtime_init(), then znr_radio_board_start(), then
// znr_bind(znr_radio_dispatch_table(), NULL), then the core 0 poll.

#ifndef ZENIBA_NET_RADIO_RUNTIME_H
#define ZENIBA_NET_RADIO_RUNTIME_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

// Claims the serial lock and the saved-selection lock, once. Call on core 0
// at boot, before znr_radio_board_start(). False on a second call or when no
// hardware lock is free.
bool znr_radio_runtime_init(void);

// Replaces the saved selection. ssid_len 1..32 and key_len 0..64 (an open
// network has key_len 0; key may then be NULL). A value outside those bounds is
// refused and changes nothing. Returns true when the record was replaced.
bool znr_radio_runtime_save_selection(const uint8_t *ssid, size_t ssid_len, const uint8_t *key,
    size_t key_len);

// Wipes and removes the saved selection. Safe when there is none.
void znr_radio_runtime_forget_selection(void);

// True when the saved selection names this SSID. Reads the name only: no key leaves
// the record. False when there is no selection or the lengths differ.
bool znr_radio_runtime_selection_names(const uint8_t *ssid, size_t ssid_len);

// Binds the Settings busy source: returns the ZNX_RADIO_PROBE_TRIAL and
// ZNX_RADIO_PROBE_WRITING bits that apply now. NULL unbinds (fail closed).
void znr_radio_runtime_bind_settings(uint32_t (*busy)(void));

#endif // ZENIBA_NET_RADIO_RUNTIME_H
