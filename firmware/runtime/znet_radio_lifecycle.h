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
// Admission and void calls. The mailbox is closed first, by
// znr_radio_dispatch_close(), so a core 1 post racing the teardown is refused or
// dropped and nothing posted afterwards is taken. The owner stops, force stop and
// reset then run from core 0 directly on the service table, never through the
// dispatch table:
//   - znr_lifecycle_quiesce(owners, n, cause) is shutdown, Sleep and USB handoff.
//     It closes admission, runs the owner stops and the force stop, then runs
//     znr_radio_service_step() until znr_radio_service_quiet() holds, for at most
//     ZNR_LIFECYCLE_QUIET_MS on core 0's clock. True only when quiet was shown; then
//     the table is unbound and admission stays closed for the power cycle, and boot
//     is refused. Closed admission is deliberate here: with the table unbound no
//     guest call reaches the mailbox. False when quiet was not shown (the service
//     never initialised, the wait ran out, or the mailbox could not be closed) or
//     when it was called off core 0 (nothing ran). A false result unbinds the table,
//     leaves admission closed and refuses boot: the caller must reboot rather than
//     power down on it. Before any board start, quiesce reopens admission and
//     returns true; if admission cannot reopen within ZNR_LIFECYCLE_IDLE_MS it
//     returns false (the fail-closed path above), never true with admission closed.
//   - znr_lifecycle_vm_reset() is a soft reset. It closes admission, waits at most
//     ZNR_LIFECYCLE_IDLE_MS for core 1 callers to leave the mailbox, resets the
//     service, then reopens admission. True only when admission is shown open again.
//     A caller that does not leave, a reopen that times out, or a missing service
//     fails the reset closed with the same fail-closed result as quiesce. After a
//     partial boot it fails closed too: unbound is not quiet.
//
// Settings busy source. znr_lifecycle_settings_busy() is what the runtime calls
// inside an adapter entry (zrb_busy_probe). It reads the Settings trial
// (znx_wifi_trial) and the profile transaction (zpv_writing). It takes no lock of
// this binding and calls into no radio code, as znet_radio_runtime.h requires.
//
// Saved-profile sync (N92). The Settings facade calls the hook macros below inside
// the admitted wrapper of each committed profile write (save, replace, edit, select,
// forget, disable, forget_network, forget_all) and of attach and reset. A write that
// admission refuses never runs and keeps the record. A write that runs forgets the
// record, except a successful save or replace with select, which stores the network
// the caller named with its key, and a successful select of the network the record
// already names, which keeps it. Attach and reset forget the record and drop any
// pending join: a USB remount may have edited the profile. The radio then refuses a
// join of the saved selection rather than joining a stale one. The hooks take only the
// saved-selection lock, so they may run on core 1.
//
// A join that saves (znet_saved_join.h) keeps the committed record while it runs: its
// profile write happens later, in the core 0 poll, once the link is up. When the join
// starts a trial, the caller's SSID and key are copied into a pending copy. Each poll
// settles that copy: a saved join stores it, a failed save (uncertain) forgets the
// record, and a failed, cancelled or replaced join wipes the copy and keeps the
// committed record. A save-join whose values do not fit the copy still runs, tracked
// without a copy: its save forgets the record instead of keeping the old one. A cancel
// settles the copy at once. A quiesce or VM reset that passes the core check wipes any
// copy under the port lock, whether it succeeds or fails. When the copy it drops was
// pending (armed or unstaged), it forgets the record as well, under the same lock: the
// trial may outlive the reset and save its network, and its settle would then find no
// copy while the record still named the old network. With no copy pending the record is
// kept. A quiesce or VM reset refused off the hardware core changes nothing, the copy
// and the record included. No copy outlives its trial's teardown.
//
// Still not synced: a select to a network the record does not name. The facade has
// no key for it (requirement 1), so the record is forgotten and the radio refuses
// rather than joins a stale key.

// Remaining requirements (not in this slice; each belongs to a gated row):
//  1. Saved key for a Settings select to another network. A select of the network
//     the record already names keeps the record (N92). A select of any other network
//     forgets it, fail closed, because the facade holds no key for that network.
//     Needed: a rule accessor that returns the selected network's SSID and key to C.
//     firmware/src/net/ffi/wifi.rs says no function returns a key, so this changes a
//     documented boundary and needs the maintainer's decision. Until then, connect()
//     with no name refuses after such a selection, until the network is saved again.
//  2. Join with save: done in N92 (znet_saved_join.h). The pending copy is settled in
//     the core 0 poll (lk_poll), so the record stores the joined network only when the
//     save succeeded. Its timing on the badge is requirement 7.
//  3. Settings double drive and transaction. Station coordination is done in N91
//     (znet_radio_admission.h): a radio transition and a Settings station call
//     each refuse while the other holds the station, in both directions. N92 slice 1
//     (this file, zeniba_wifi_native.c) puts every committed profile write under the
//     same admission, with the record update inside the admitted call, and forgets the
//     record on attach and reset. N92 slice 2 settles a join-with-save in the poll,
//     under the same port lock. Still open, needed before the gate opens: (a) attach
//     and reset are not admitted, so a service swap can overlap a radio transition;
//     the lifecycle quiesce must run first (item 5), and an admission rule for the
//     swap itself is still needed; the pending join is dropped there, but the swap
//     itself is not yet ordered against a transition; (b) a select to another network
//     (item 1). This gate must stay at 0 in every image.
//  4. Probe timing. zpv_writing() and znx_wifi_trial() are read once per adapter
//     entry. A Settings write that starts just after the read is not seen by that
//     entry. The radio refuses only what it sees at entry.
//  5. Image wiring. Nothing calls this file yet: the image start must call
//     znr_lifecycle_boot() on core 0 after its own init; the core 0 loop must call
//     znr_lifecycle_poll() every service step; Sleep, USB handoff and shutdown
//     must call znr_lifecycle_quiesce() from core 0 with each stopped owner, and a
//     false result must not be treated as done; the soft reset calls
//     znr_lifecycle_vm_reset(). The image also needs ZNR_RADIO_LIFECYCLE=1 (for profile_vfs.c too, which
//     compiles zpv_writing only with the flag), the link of znet_radio_lifecycle.c
//     and the zeniba_wifi_native.c hooks active.
//  6. Board start failure. A failed board start unbinds the table, but the
//     hardware may be partly up. Needed: the image's recovery policy (a reboot
//     when the cleanup cannot be shown, as znet_radio.h describes).
//  7. Hardware bounds. The post-TAKEN wait and the core 0 poll cadence need
//     measurements on the badge (runtime acceptance items 2 and 3). The host
//     test shows ordering and refusals only.
//  8. DHCP. The stock DHCP server must not run while the radio owns the AP: the
//     build needs CYW43_NETUTILS' stock start off and ZRB_STOCK_AP_DHCP_OFF set,
//     and the image audit must show nothing listens on port 67 in the radio's
//     mode (runtime acceptance item 1). The DHCP owner guard in
//     znet_radio_runtime.h is host-tested only. Until the audit passes on the
//     image, DHCP ownership is not established and the gate stays at 0.
//  9. The budgets (item 6), the managed socket and the portal are separate rows.
// 10. Admission contention (N91, pre-enable). Every core 0 step takes radio admission
//     (znr_radio_service_step) even when the radio is idle, and a step is refused while
//     a Settings station call counts. Effects: (a) a core 1 Settings call can be refused
//     BUSY for the brief window of an idle step, a false contention; (b) while a long
//     Settings call runs, idle deadlines are deferred until it ends. Neither can
//     overlap a radio transition, so safety holds. A fix needs a read-only rules query
//     that says whether a tick would act (so an idle step takes no admission). Without
//     it the step stays as it is, and the gate must stay at 0. Remaining saved-selection
//     dependencies (item 3 (a) to (c)) are still open, and the Settings busy probe reads
//     the trial and writing bits unlocked (znet_radio_admission.h, exceptions and lock order).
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
    uint32_t quiesces;         // teardowns that proved quiet and unbound
    uint32_t quiesce_refused;  // quiesce calls off core 0: nothing ran
    uint32_t quiesce_incomplete; // teardowns that could not prove quiet (fail closed)
    uint32_t quiet_steps;      // service steps a teardown ran while it waited for quiet
    uint32_t quiet_timeouts;   // teardowns whose bounded wait for quiet ran out
    uint32_t resumes;          // starts after a proven teardown
    uint32_t resume_refused;   // resumes off core 0, without a proven teardown, or while bound
    uint32_t vm_resets;        // VM resets that reset the service and reopened admission
    uint32_t vm_reset_refused; // VM resets off core 0: nothing ran
    uint32_t vm_reset_incomplete; // VM resets that could not prove an idle mailbox (fail closed)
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
// it ran; false when called off core 0 (nothing ran) or when quiet was not shown.
// Before any board start, a quiesce returns true and runs nothing. On core 0 it then
// wipes the pending join copy, and forgets the record when a copy was pending.
bool znr_lifecycle_quiesce(const znr_lifecycle_owner_t *owners, size_t n, uint8_t cause);

// Core 0 only. The next start of the network service in one power cycle, after a
// quiesce that returned true: Sleep and wake, USB entry and exit, a soft reset. It
// resets the rules, so no grant and no switch of the time before is left, then opens
// admission and binds the table. It starts no radio. False when the last teardown
// proved nothing, while bound, or off core 0 (nothing ran); also false, with
// everything closed as after a failed quiesce, when the reset shows no quiet radio.
bool znr_lifecycle_resume(void);

// Core 0 only. A soft reset: drops a posted call and, when bound, resets the
// service after it closes admission and waits for callers. True when it ran. On
// core 0 it then wipes the pending join copy as quiesce does, whatever the result.
bool znr_lifecycle_vm_reset(void);

// Settings hooks. Both return nothing useful to the facade: a refusal is
// counted, and the record is left empty.
bool znr_lifecycle_saved_selected(const uint8_t *ssid, size_t sl, const uint8_t *key, size_t kl);
void znr_lifecycle_saved_changed(void);
// True when the saved record names this SSID (no key is read out).
bool znr_lifecycle_saved_names(const uint8_t *ssid, size_t sl);

// The pending copy of a join that saves (N92, znet_saved_join.h). Start: a join
// started a trial (arm) or did not. Settle: after each poll, with the trial it left.
// Drop: attach and reset. All run under the port lock.
void znr_lifecycle_saved_join_start(bool arm, uint32_t n, const uint8_t *ssid, size_t sl,
    const uint8_t *key, size_t kl);
void znr_lifecycle_saved_join_settle(bool have, uint32_t n, uint8_t phase);
void znr_lifecycle_saved_join_drop(void);

// The Settings busy source (ZNX_RADIO_PROBE_TRIAL | ZNX_RADIO_PROBE_WRITING bits).
uint32_t znr_lifecycle_settings_busy(void);

znr_lifecycle_stats_t znr_lifecycle_stats(void);

// Hook sites (N92). The facade (zeniba_wifi_native.c) calls these inside the admitted,
// port-locked wrapper of each call that can change the committed profile, with the
// call's own result, so the record and the profile change together and no radio
// transition can run between them. With the gate at 0 each macro expands to nothing,
// so the facade's arguments are not evaluated and no code is emitted: the existing
// images keep their linked size and their audit pins.
//   ZNR_SAVED_EDIT(rc, selected, ssid, sl, key, kl)  a save or replace. A success
//                                                    (rc == 0) with selected stores
//                                                    the record from the caller's
//                                                    ssid and key. Any other result
//                                                    forgets it: a write that ran may
//                                                    have changed the profile.
//   ZNR_SAVED_SELECT(rc, ssid, sl)                   a select. A success (rc == 0) of
//                                                    the network the record names keeps
//                                                    it. Any other result forgets it.
//   ZNR_SAVED_CHANGED()                              a profile write that ran (edit,
//                                                    forget, disable, the network
//                                                    forgets): forgets the record,
//                                                    whatever the result.
//   ZNR_SAVED_JOIN_DROP()                            attach and reset: wipes any pending
//                                                    join copy. The record is forgotten
//                                                    by ZNR_SAVED_CHANGED() beside it.
// A join that saves is not a macro: the facade calls znr_lifecycle_saved_join_start
// when its join starts a trial, and znr_lifecycle_saved_join_settle after each poll.
// A call that admission refuses never runs and never reaches these hooks, so its record
// is kept, and so is the profile it did not change.
#if ZNR_RADIO_LIFECYCLE
#define ZNR_SAVED_EDIT(rc, selected, ssid, sl, key, kl) \
    do { \
        if ((rc) == 0 && (selected)) { \
            (void)znr_lifecycle_saved_selected((ssid), (sl), (key), (kl)); \
        } else { \
            znr_lifecycle_saved_changed(); \
        } \
    } while (0)
#define ZNR_SAVED_SELECT(rc, ssid, sl) \
    do { \
        if ((rc) != 0 || !znr_lifecycle_saved_names((ssid), (sl))) { \
            znr_lifecycle_saved_changed(); \
        } \
    } while (0)
#define ZNR_SAVED_CHANGED() znr_lifecycle_saved_changed()
#define ZNR_SAVED_JOIN_DROP() znr_lifecycle_saved_join_drop()
#else
#define ZNR_SAVED_EDIT(rc, selected, ssid, sl, key, kl) ((void)0)
#define ZNR_SAVED_SELECT(rc, ssid, sl) ((void)0)
#define ZNR_SAVED_CHANGED() ((void)0)
#define ZNR_SAVED_JOIN_DROP() ((void)0)
#endif

#endif // ZENIBA_NET_RADIO_LIFECYCLE_H
