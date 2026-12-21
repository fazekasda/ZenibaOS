// SPDX-License-Identifier: Apache-2.0
//
// The production lifecycle of the radio runtime (plan row N89): boot, the core 0
// poll, the void lifecycle calls (owner stop, force stop, VM reset) run from core
// 0 directly, the Settings busy source and the saved-profile sync. It binds the
// N88 runtime (znet_radio_runtime.h) and dispatch (znet_radio_dispatch.h) into
// one sequence. Defined in znet_radio_lifecycle.c.
//
// Compile-time gate. Everything below is compiled only with
// ZNR_RADIO_LIFECYCLE=1. It is 0 by default, and no current image defines it or
// links znet_radio_lifecycle.c. With the gate at 0 the Settings hooks below are
// empty statements, so the Settings code is unchanged.
//
// Boot, once per power cycle, on core 0:
//   znr_lifecycle_boot()
//     1. refuses off core 0 and refuses a second boot;
//     2. znr_radio_runtime_init()          (fails: nothing is bound);
//     3. znr_radio_runtime_bind_settings() (the Settings busy source);
//     4. znr_radio_board_start()           (fails: nothing is bound);
//     5. znr_bind(dispatch table)          the only point a guest can reach the radio.
//   Every failure leaves the table unbound, so a guest's claim gets ENODEV. The
//   service is never reached with a half-started runtime.
//
// Core 0 poll. znr_lifecycle_poll() runs once per service step on core 0 and
// serves at most one posted guest call (znr_radio_dispatch_poll). It does nothing
// before a successful boot or after quiesce.
//
// Void lifecycle calls. Owner stop, force stop and VM reset must not depend on the
// one shared mailbox: a call posted by core 1 may be refused while the mailbox is
// busy, and its answer never comes back. So these run from core 0 directly on the
// service table, and never through the dispatch table:
//   - znr_lifecycle_quiesce(owners, n, cause) is shutdown, Sleep and USB handoff.
//     It drops a call core 1 has posted but core 0 has not taken, calls owner
//     stop for each listed instance, then force stop, and then unbinds the table.
//     It returns true only when all of that ran on core 0. The table stays
//     unbound until the next power cycle, so no guest reaches the radio after it.
//     Off core 0 it returns false and runs nothing: the caller must treat the
//     teardown as not done and must not power down the radio on that evidence.
//   - znr_lifecycle_vm_reset() is a soft reset. It drops a posted call and
//     resets the service (new epoch) when the table is bound.
//
// Settings busy source. znr_lifecycle_settings_busy() is what the runtime calls
// inside an adapter entry (zrb_busy_probe). It reads the Settings trial
// (znx_wifi_trial) and the profile transaction (zpv_writing). It takes no lock of
// this binding and calls into no radio code, as znet_radio_runtime.h requires.
//
// Saved-profile sync. The Settings facade (zeniba_wifi_native.c) calls one of the
// two hooks below after each successful Settings write, through the macros, so the
// radio's saved record matches the Settings selection:
//   ZNR_SAVED_SELECTED(ssid, sl, key, kl)  the network Settings now selects, with its key;
//   ZNR_SAVED_CHANGED()                    any other change: the record is forgotten.
// Fail closed: a refused record, or a change whose key the caller does not have,
// leaves no record. The radio then refuses a join of the saved selection instead
// of joining a stale one. Both hooks take only the saved-selection lock, so they
// may run on core 1.

// Remaining requirements (not in this slice; each belongs to a gated row):
//  1. Saved key for Settings select. The Settings select, replace and join paths
//     carry no key that the facade can read back, so a select forgets the radio
//     record (fail closed). Needed: a rule accessor that returns the selected
//     network's SSID and key to C for the sync (firmware/src/net/ffi/wifi.rs),
//     then select can store the record. Until then, connect() with no name
//     refuses after a selection change, until the network is saved again.
//  2. Join with save. The record is forgotten before the outcome is known. Needed:
//     store the record only when the trial reports the network as saved.
//  3. Settings start while a radio switch runs. The radio reads the Settings
//     trial and transaction bits and refuses; the reverse direction is not
//     covered. The Settings join path does not yet read the radio's switch state
//     (a znr_lifecycle_radio_busy() seam is not written), so the station could be
//     driven by both at once. This is the open station coordination item.
//  4. Probe timing. zpv_writing() and znx_wifi_trial() are read once per adapter
//     entry. A Settings write that starts just after the read is not seen by that
//     entry. The radio refuses only what it sees at entry.
//  5. Image wiring. Nothing calls this file yet: the image start must call
//     znr_lifecycle_boot() on core 0 after its own init; the core 0 loop must call
//     znr_lifecycle_poll() every service step; Sleep, USB handoff and shutdown
//     must call znr_lifecycle_quiesce() from core 0 with each stopped owner, and a
//     false result must not be treated as done; the soft reset calls
//     znr_lifecycle_vm_reset(). The image also needs ZNR_RADIO_LIFECYCLE=1, the
//     link of znet_radio_lifecycle.c and the zeniba_wifi_native.c hooks active.
//  6. Board start failure. A failed board start unbinds the table, but the
//     hardware may be partly up. Needed: the image's recovery policy (a reboot
//     when the cleanup cannot be shown, as znet_radio.h describes).
//  7. Hardware bounds. The post-TAKEN wait and the core 0 poll cadence need
//     measurements on the badge (runtime acceptance items 2 and 3). The host
//     test shows ordering and refusals only.
//  8. The DHCP owner guard, the image audit (runtime acceptance item 1), the
//     budgets (item 6), the managed socket and the portal are separate rows.
//
// Not changed here. The station snapshot (zn_station_snapshot) and the board's
// refusal and renumber handling are the N88 board's; this file does not observe
// the station.

#ifndef ZENIBA_NET_RADIO_LIFECYCLE_H
#define ZENIBA_NET_RADIO_LIFECYCLE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifndef ZNR_RADIO_LIFECYCLE
#define ZNR_RADIO_LIFECYCLE 0
#endif

// An owner instance that is stopped, for znr_lifecycle_quiesce().
typedef struct {
    uint8_t slot;
    uint32_t generation;
} znr_lifecycle_owner_t;

typedef struct {
    uint32_t boots;            // successful boots
    uint32_t boot_refused;     // boots off core 0, or a second boot
    uint32_t boot_failed;      // runtime init or board start failed; nothing bound
    uint32_t polls;            // core 0 polls that ran
    uint32_t poll_wrong_core;  // polls off core 0: nothing ran
    uint32_t max_poll_gap_ms;  // longest gap between two core 0 polls, once bound
    uint32_t quiesces;         // quiesce calls that ran on core 0 and unbound
    uint32_t quiesce_refused;  // quiesce calls off core 0: nothing ran
    uint32_t dropped;          // posted calls dropped by a quiesce or reset
    uint32_t vm_resets;        // VM resets that ran on core 0
    uint32_t vm_reset_refused; // VM resets off core 0: nothing ran
    uint32_t saved_selected;   // saved records stored
    uint32_t saved_refused;    // saved records refused (the old record was forgotten)
    uint32_t saved_changed;    // saved records forgotten on a Settings change
    uint32_t settings_probes;  // Settings busy reads
} znr_lifecycle_stats_t;

// Boot, once, on core 0 (see the sequence above). Returns ZNR_OK (0) when the
// table is bound, else the status that refused it (ZNR_E_INVAL, or the board's).
int znr_lifecycle_boot(void);

// True after a successful boot and before a quiesce.
bool znr_lifecycle_bound(void);

// Core 0, once per service step. Serves at most one posted call.
void znr_lifecycle_poll(void);

// Core 0 only. Shutdown, Sleep and USB handoff. Runs the owner stops, then the
// force stop with cause, directly on the service table, then unbinds. True when
// it ran; false when called off core 0 (nothing ran). Before a boot, a quiesce
// returns true and runs nothing: no radio state can exist.
bool znr_lifecycle_quiesce(const znr_lifecycle_owner_t *owners, size_t n, uint8_t cause);

// Core 0 only. A soft reset: drops a posted call and, when bound, resets the
// service. True when it ran; false off core 0.
bool znr_lifecycle_vm_reset(void);

// Settings hooks. Both return nothing useful to the facade: a refusal is
// counted, and the record is left empty.
bool znr_lifecycle_saved_selected(const uint8_t *ssid, size_t sl, const uint8_t *key, size_t kl);
void znr_lifecycle_saved_changed(void);

// The Settings busy source (ZNX_RADIO_PROBE_TRIAL | ZNX_RADIO_PROBE_WRITING bits).
uint32_t znr_lifecycle_settings_busy(void);

znr_lifecycle_stats_t znr_lifecycle_stats(void);

#if ZNR_RADIO_LIFECYCLE
#define ZNR_SAVED_SELECTED(ssid, sl, key, kl) ((void)znr_lifecycle_saved_selected((ssid), (sl), (key), (kl)))
#define ZNR_SAVED_CHANGED() znr_lifecycle_saved_changed()
#else
#define ZNR_SAVED_SELECTED(ssid, sl, key, kl) ((void)0)
#define ZNR_SAVED_CHANGED() ((void)0)
#endif

#endif // ZENIBA_NET_RADIO_LIFECYCLE_H
