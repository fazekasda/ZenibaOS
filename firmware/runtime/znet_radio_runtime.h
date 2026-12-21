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

// Binds the Settings busy source: returns the ZNX_RADIO_PROBE_TRIAL and
// ZNX_RADIO_PROBE_WRITING bits that apply now. NULL unbinds (fail closed).
void znr_radio_runtime_bind_settings(uint32_t (*busy)(void));

#endif // ZENIBA_NET_RADIO_RUNTIME_H
