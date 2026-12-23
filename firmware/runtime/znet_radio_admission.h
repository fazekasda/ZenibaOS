// SPDX-License-Identifier: Apache-2.0
//
// Station admission (plan row N91). It decides which side may drive the station
// at one time, in both directions:
//   - a radio transition: the radio service adapter (znet_radio_service.c) holds
//     admission from an entry that can start driver work until the transition has
//     ended, that is, no driver action waits and no switch has reported;
//   - Settings station operations: the Settings facade (zeniba_wifi_native.c)
//     holds one count per station-changing call (join, reconnect, start, cancel,
//     disable and the forgets). Counts nest, so a call made inside another is fine.
// The two never overlap. A side that asks while the other holds admission is
// refused at once: the radio entry returns ZNR_E_BUSY, a Settings call raises
// WifiError with state REFUSED (or its outcome is REFUSED). Nothing waits and
// nothing is queued, so a refused caller changes nothing and may retry.
//
// Policy. The radio side reuses the rules' own reading of Settings state: a
// Settings trial and a profile write already block a switch through the busy
// probe (ZNX_RADIO_PROBE_TRIAL and _WRITING). Admission covers what the probe
// cannot see: a reconnect, a start or a stop of the station that is not a trial.
// Admission does not change any rule.
//
// Lock order, outermost first:
//   1. the radio serial lock (zrb_serial_lock, held by an adapter entry) or the
//      Settings lock (zwn_port_lock);
//   2. admission. It is one atomic word with no lock of its own, and it takes no
//      lock while it holds the word, so it never waits and cannot deadlock.
// Settings never takes the serial lock, and the busy probe takes no Settings
// lock: it reads the trial bit through znx_wifi_trial (a read of a Cell in the Rust
// shim, no lock) and the writing bit through zpv_writing (a plain flag). So no
// lock is ever nested inside the other side's lock. Those probe reads are not
// synchronized with core 1 Settings writes. That is pre-existing, admission does
// not cover it, and it is a pre-enable requirement (znet_radio_lifecycle.h, item 10).
//
// Exceptions. A counted call must not leave by a MicroPython exception. An nlr
// longjmp skips the leave and leaks the count, which refuses Settings until the
// power cycle. Rules and service callbacks return codes and run no Python, as
// zwn_port_lock() already requires. A change that adds a raising path must add the
// leave on that path first.
//
// Deterministic tests. ZNR_ADM_RACE_POINT() runs inside the compare-and-swap loop
// of each admission call, after its check and before its swap. A test defines it
// (hook seam) to run the other side in that window, so the race is ordered, not
// timed. It defaults to nothing.
//
// Profile writes (N92 slice 1). Save, replace, edit, select, forget, disable and the
// network forgets run admitted, and the saved record is updated inside the same count
// (zeniba_wifi_native.c, LK_PROFILE_R). Attach and reset are not admitted: they forget
// the record and run as before. Still open, and listed in znet_radio_lifecycle.h,
// requirement 3: the join-with-save outcome (its profile write runs in the poll), the
// admission of the service swap, and a record that is reverted rather than forgotten.
// Only the CTF image links this file (CTF12).

#ifndef ZENIBA_NET_RADIO_ADMISSION_H
#define ZENIBA_NET_RADIO_ADMISSION_H

#include <stdbool.h>
#include <stdint.h>

#include "zeniba_wifi_native.h"

#ifndef ZNR_ADM_RACE_POINT
#define ZNR_ADM_RACE_POINT() ((void)0)
#endif

typedef struct {
    uint32_t radio_admitted;   // radio transitions that took admission
    uint32_t radio_refused;    // radio transitions refused: Settings had the station
    uint32_t settings_admitted; // Settings station calls that took a count
    uint32_t settings_refused;  // Settings station calls refused: a transition had it
} znr_adm_stats_t;

// Radio side. True when the caller holds admission after the call: a new
// transition took it, or it already held it (a transition still running). False
// when Settings station calls hold the station; nothing changes then. There is
// one radio owner at a time: the adapter's serial lock serializes its entries, so
// the second case is always the same transition, not a second caller.
bool znr_adm_radio_begin(void);
// Ends the radio's admission. Call only when the transition has ended. A call
// with no admission held does nothing.
void znr_adm_radio_end(void);
bool znr_adm_radio_active(void);

// Settings side. True when the call may run and holds one count, which
// znr_adm_settings_leave() gives back. False when a radio transition holds the
// station; then the call must not run and no count is held.
bool znr_adm_settings_enter(void);
void znr_adm_settings_leave(void);
uint32_t znr_adm_settings_count(void);

// The refusals the Settings facade reports: a WifiError text for a call that
// returns an error, or the REFUSED outcome of a reconnect. Both fill their
// argument completely; neither changes admission.
void znr_adm_settings_refuse(zwn_err_t *err);
void znr_adm_settings_refuse_outcome(zwn_outcome_t *out);

znr_adm_stats_t znr_adm_stats(void);

#endif // ZENIBA_NET_RADIO_ADMISSION_H
