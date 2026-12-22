// SPDX-License-Identifier: Apache-2.0
//
// The pending saved record of a join that saves (N92, requirement 2). A join with
// save=1 changes the committed profile only in the core 0 poll, when its link is up
// (join.rs poll_trial). Until then the committed selection is the one the radio
// already holds, so the record is kept while the join runs. The caller's SSID and key
// are copied here when the join starts a trial, and the poll settles the copy:
//   - Saved: the profile was saved and selected. The record stores the copy.
//   - ConnectedNotSaved: the save failed, possibly after a partial write. The record
//     is forgotten, never kept (uncertain write).
//   - Failed, Cancelled, or a trial that was replaced or ended: nothing was written.
//     The copy is wiped and the committed record stays.
//   - Joining: nothing yet. The copy stays.
// A copy belongs to one trial, by its number. Every copy is wiped when it is dropped.
//
// A save-join trial whose values do not fit the copy (N92 follow-up) is still tracked:
// it is marked unstaged, with no copy. Its settle never keeps the old record. Saved
// forgets it, because the committed record would otherwise name the old network after
// the new one was saved. Connected-not-saved forgets it too; failed, cancelled or
// replaced leave the record alone, as for a copy.
//
// Pure logic: the caller passes the record operations, so the host test runs this
// file as it is. Called only under the port lock (zeniba_wifi_native.c). Defined in
// znet_saved_join.c. The lifecycle binds it to the saved record (znet_radio_lifecycle.c).

#ifndef ZENIBA_NET_RUNTIME_SAVED_JOIN_H
#define ZENIBA_NET_RUNTIME_SAVED_JOIN_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "zeniba_wifi_native.h"

#define ZNR_SJ_SSID_MAX ZWN_SSID_MAX
#define ZNR_SJ_KEY_MAX 64u

typedef struct {
    bool armed;    // a copy is held for trial n
    bool unstaged; // a save-join trial n runs with no copy: its values did not fit
    uint32_t n;    // the trial this copy (or unstaged trial) belongs to
    uint8_t ssid_len;
    uint8_t key_len;
    uint8_t ssid[ZNR_SJ_SSID_MAX];
    uint8_t key[ZNR_SJ_KEY_MAX];
} znr_saved_join_t;

// What settling does to the committed record. store takes the record's own bounds
// and refuses by forgetting, so the caller's record never keeps a stale key.
typedef struct {
    void (*store)(const uint8_t *ssid, size_t sl, const uint8_t *key, size_t kl);
    void (*forget)(void);
} znr_saved_join_ops_t;

// Wipes the copy. Safe when nothing is armed.
void znr_saved_join_drop(znr_saved_join_t *p);

// True when a save-join trial is pending: a copy is armed, or the trial runs unstaged.
// A teardown that drops a pending trial must not leave the record it may replace
// (znet_radio_lifecycle.c). Reads only.
bool znr_saved_join_pending(const znr_saved_join_t *p);

// A join started a trial (arm) or did not. Any earlier copy is dropped first. A join
// that does not save (arm false) keeps nothing. A save-join (arm true) holds a copy
// when the values fit the copy's bounds; otherwise it is marked unstaged for trial n,
// fail closed, and no copy is kept.
void znr_saved_join_start(znr_saved_join_t *p, bool arm, uint32_t n, const uint8_t *ssid,
    size_t sl, const uint8_t *key, size_t kl);

// After a poll or a cancel. have and n are the trial the poll left (have false when there
// is none), phase is its ZWN_T_* phase. Settles the copy as described above, then wipes
// it when it is no longer pending.
void znr_saved_join_settle(znr_saved_join_t *p, const znr_saved_join_ops_t *ops, bool have,
    uint32_t n, uint8_t phase);

#endif // ZENIBA_NET_RUNTIME_SAVED_JOIN_H
