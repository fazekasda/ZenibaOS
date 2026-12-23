// SPDX-License-Identifier: Apache-2.0
//
// The production lifecycle of the radio runtime (plan row N89). See
// znet_radio_lifecycle.h for the boot sequence, the core 0 rules and the Settings
// hooks. Compiled only with ZNR_RADIO_LIFECYCLE=1; the image links it with that
// option only once its gated row enables it.

#include "znet_radio_lifecycle.h"

#if ZNR_RADIO_LIFECYCLE

#include <stdbool.h>
#include <string.h>

#include "../net/radio_rules.h"
#include "znet_radio.h"
#include "znet_radio_board.h"
#include "znet_radio_dispatch.h"
#include "znet_radio_runtime.h"
#include "znet_radio_service.h"
#include "znet_saved_join.h"
#include "zeniba_wifi_native.h"

// Bounds, on core 0's clock. A teardown that cannot show quiet within
// ZNR_LIFECYCLE_QUIET_MS fails closed. A reset waits at most
// ZNR_LIFECYCLE_IDLE_MS for core 1 callers to leave the mailbox.
#ifndef ZNR_LIFECYCLE_QUIET_MS
#define ZNR_LIFECYCLE_QUIET_MS 2000u
#endif
#ifndef ZNR_LIFECYCLE_IDLE_MS
#define ZNR_LIFECYCLE_IDLE_MS 200u
#endif

// Settings state (zeniba_net_service.c, firmware/net/profile_vfs.c). Read-only
// here: the trial and the profile transaction are changed only by their owners.
int znx_wifi_trial(zwn_trial_t *out);
int zpv_writing(void);

// The pending copy of a join that saves (N92, znet_saved_join.h). Only the port lock
// touches it: the facade calls its settle and start inside the locked wrappers, and the
// teardowns wipe it under the lock.
static znr_saved_join_t pending_join;

static struct {
    // The board start was entered. From then on the hardware may be touched, even
    // if the boot failed. A teardown must then prove quiet; it may not assume
    // nothing ran.
    bool board_called;
    bool bound;      // the table is bound and the core 0 poll runs
    bool stopped;    // a quiesce ran to quiet: boot refused for the power cycle
    bool quiet;      // the last teardown proved quiet: a resume is allowed
    bool poll_seen;  // last_poll_ms holds a poll time
    uint32_t last_poll_ms;
    znr_lifecycle_stats_t stats;
} L;

// ---- boot ---------------------------------------------------------------------

static void refuse_boot(void) {
    L.stats.boot_failed++;
    znr_bind(NULL, NULL); // fail closed: whatever was bound before is removed
}

int znr_lifecycle_boot(void) {
    if (zrb_core() != ZRB_HW_CORE || L.bound || L.board_called || L.stopped) {
        L.stats.boot_refused++;
        return ZNR_E_INVAL;
    }
    if (!znr_radio_runtime_init()) {
        // Nothing has reached the board: the runtime was not initialised.
        refuse_boot();
        return ZNR_E_INVAL;
    }
    znr_radio_runtime_bind_settings(znr_lifecycle_settings_busy);
    L.board_called = true;
    int rc = znr_radio_board_start();
    if (rc != ZNR_OK) {
        refuse_boot(); // the hardware may be partly up: a teardown must prove quiet
        return rc;
    }
    znr_bind(znr_radio_dispatch_table(), NULL);
    L.bound = true;
    L.stats.boots++;
    return ZNR_OK;
}

bool znr_lifecycle_bound(void) {
    return L.bound;
}

// ---- core 0 poll -----------------------------------------------------------------

void znr_lifecycle_poll(void) {
    if (!L.bound) {
        return;
    }
    if (zrb_core() != ZRB_HW_CORE) {
        L.stats.poll_wrong_core++;
        return;
    }
    uint32_t now = zrb_now_ms();
    if (L.poll_seen) {
        uint32_t gap = now - L.last_poll_ms;
        if (gap > L.stats.max_poll_gap_ms) {
            L.stats.max_poll_gap_ms = gap;
        }
    }
    L.poll_seen = true;
    L.last_poll_ms = now;
    L.stats.polls++;
    znr_radio_dispatch_poll();
}

// ---- void lifecycle calls, core 0 directly ------------------------------------------

// A teardown or reset that cannot prove its result: the table is unbound, admission
// stays closed, boots are refused for the rest of the power cycle, and the result is
// false. The image must then reboot. A false result never leaves admission open
// behind an unbound table, and no success is reported with admission closed.
static bool fail_teardown(void) {
    znr_bind(NULL, NULL);
    L.bound = false;
    L.quiet = false; // no resume either: only a reboot helps
    L.stopped = true;
    L.stats.quiesce_incomplete++;
    return false;
}

// Drives the service until it reports quiet, or until the bound passes on core
// 0's clock. Each step is one core 0 service step, run directly (not through the
// mailbox). An asynchronous action ends on a later step, so the wait is bounded
// by time, not by a fixed step count.
static bool drive_to_quiet(void) {
    uint32_t start = zrb_now_ms();
    for (;;) {
        if (znr_radio_service_quiet()) {
            return true;
        }
        if (zrb_now_ms() - start >= ZNR_LIFECYCLE_QUIET_MS) {
            L.stats.quiet_timeouts++;
            return false;
        }
        znr_radio_service_step();
        L.stats.quiet_steps++;
    }
}

static void forget_joined(void);

// N92 follow-up: a teardown or reset that passes the core check leaves no pending join
// copy behind, whether it succeeds or fails. A call refused off the hardware core
// changes nothing, the copy and the record included: the radio keeps running and the
// trial still settles.
//
// N93 follow-up: when the dropped copy was pending (armed or unstaged), the record is
// forgotten as well, as a settle does after an uncertain save. The Settings trial may
// outlive the reset and save its network later; its settle then finds no copy, and a
// kept record would still name the old network. With nothing pending the record stays.
// Quiesce and VM reset follow the same rule. Forgetting clears only the runtime's RAM
// record (znr_radio_runtime_forget_selection); it writes no profile and calls no radio.
//
// The copy and the record change under the port lock, as the settle's do. This function
// takes the lock itself, after the teardown steps; none of those steps takes it. The
// lock is recursive (zeniba_net_service.c), so a core 0 caller that already holds it
// may call quiesce or vm_reset too.
static void wipe_pending_join(void) {
    zwn_port_lock();
    bool pending = znr_saved_join_pending(&pending_join);
    znr_saved_join_drop(&pending_join);
    if (pending) {
        forget_joined();
    }
    zwn_port_unlock();
}

static bool quiesce_steps(const znr_lifecycle_owner_t *owners, size_t n, uint8_t cause) {
    // Admission closes first. A post racing this call is either refused or was
    // admitted before it and is dropped here. Nothing posted later is taken.
    if (!znr_radio_dispatch_close()) {
        return fail_teardown();
    }
    if (!L.board_called) {
        // The board was never entered: no hardware was touched, so there is
        // nothing to stop. Admission reopens, so the first boot stays allowed. If it
        // cannot reopen in time, the result is a failure, not success.
        if (!znr_radio_dispatch_reopen(ZNR_LIFECYCLE_IDLE_MS)) {
            return fail_teardown();
        }
        return true;
    }
    const znr_service_t *s = znr_radio_service_table();
    if (s == NULL) {
        // The board was entered, but the service never initialised: its state
        // cannot be driven, so quiet cannot be shown. Fail closed.
        return fail_teardown();
    }
    for (size_t i = 0; i < n; i++) {
        s->owner_stopped(NULL, owners[i].slot, owners[i].generation);
    }
    s->force_stop(NULL, cause);
    if (!drive_to_quiet()) {
        return fail_teardown();
    }
    znr_bind(NULL, NULL);
    L.bound = false;
    L.stopped = true;
    L.stats.quiesces++;
    L.quiet = true;
    return true;
}

bool znr_lifecycle_quiesce(const znr_lifecycle_owner_t *owners, size_t n, uint8_t cause) {
    // A call off the hardware core is refused before anything changes.
    if (zrb_core() != ZRB_HW_CORE) {
        L.stats.quiesce_refused++;
        return false;
    }
    bool ok = quiesce_steps(owners, n, cause);
    wipe_pending_join();
    return ok;
}

static bool vm_reset_steps(void) {
    // Close, then wait for core 1 callers to leave, then reset, then reopen. A
    // caller that cannot leave in time, or a reopen that cannot be shown, fails the
    // reset closed: the result is false and nothing reports success with admission
    // closed.
    if (!znr_radio_dispatch_close()) {
        L.stats.vm_reset_incomplete++;
        return fail_teardown();
    }
    if (!L.bound) {
        if (L.board_called) {
            // A partial boot: the service state is unknown, and unbound is not quiet.
            L.stats.vm_reset_incomplete++;
            return fail_teardown();
        }
        // Never booted: nothing to reset. Admission must reopen for the first boot.
        if (!znr_radio_dispatch_reopen(ZNR_LIFECYCLE_IDLE_MS)) {
            L.stats.vm_reset_incomplete++;
            return fail_teardown();
        }
        L.stats.vm_resets++;
        return true;
    }
    if (!znr_radio_dispatch_wait_idle(ZNR_LIFECYCLE_IDLE_MS)) {
        L.stats.vm_reset_incomplete++;
        return fail_teardown();
    }
    const znr_service_t *s = znr_radio_service_table();
    if (s == NULL) {
        // Bound, but the service is not there: its state cannot be reset. Fail closed.
        L.stats.vm_reset_incomplete++;
        return fail_teardown();
    }
    s->reset(NULL);
    if (!znr_radio_dispatch_reopen(ZNR_LIFECYCLE_IDLE_MS)) {
        L.stats.vm_reset_incomplete++;
        return fail_teardown();
    }
    L.stats.vm_resets++;
    return true;
}

bool znr_lifecycle_vm_reset(void) {
    // A call off the hardware core is refused before anything changes.
    if (zrb_core() != ZRB_HW_CORE) {
        L.stats.vm_reset_refused++;
        return false;
    }
    bool ok = vm_reset_steps();
    wipe_pending_join();
    return ok;
}

// ---- resume ------------------------------------------------------------------------

bool znr_lifecycle_resume(void) {
    if (zrb_core() != ZRB_HW_CORE || L.bound || !L.quiet) {
        L.stats.resume_refused++;
        return false;
    }
    L.quiet = false; // a new teardown must prove it again
    const znr_service_t *s = znr_radio_service_table();
    if (s == NULL) {
        return fail_teardown();
    }
    // The rules drop every grant of the time before. They start nothing.
    s->reset(NULL);
    if (!drive_to_quiet() || !znr_radio_dispatch_reopen(ZNR_LIFECYCLE_IDLE_MS)) {
        return fail_teardown();
    }
    znr_bind(znr_radio_dispatch_table(), NULL);
    L.bound = true;
    L.stopped = false;
    L.poll_seen = false; // the time without a poll is not a gap
    L.stats.resumes++;
    return true;
}

// ---- Settings ----------------------------------------------------------------------

bool znr_lifecycle_saved_selected(const uint8_t *ssid, size_t sl, const uint8_t *key, size_t kl) {
    if (znr_radio_runtime_save_selection(ssid, sl, key, kl)) {
        L.stats.saved_selected++;
        return true;
    }
    // A refused record must not leave the previous selection behind.
    znr_radio_runtime_forget_selection();
    L.stats.saved_refused++;
    return false;
}

void znr_lifecycle_saved_changed(void) {
    znr_radio_runtime_forget_selection();
    L.stats.saved_changed++;
}

bool znr_lifecycle_saved_names(const uint8_t *ssid, size_t sl) {
    return znr_radio_runtime_selection_names(ssid, sl);
}

// The pending copy of a join that saves (N92). Only the port lock touches it: the
// facade calls these inside its locked wrappers, on either core.
static void store_joined(const uint8_t *ssid, size_t sl, const uint8_t *key, size_t kl) {
    (void)znr_lifecycle_saved_selected(ssid, sl, key, kl);
}

static void forget_joined(void) {
    znr_lifecycle_saved_changed();
}

static const znr_saved_join_ops_t joined_ops = {store_joined, forget_joined};

void znr_lifecycle_saved_join_start(bool arm, uint32_t n, const uint8_t *ssid, size_t sl,
    const uint8_t *key, size_t kl) {
    znr_saved_join_start(&pending_join, arm, n, ssid, sl, key, kl);
}

void znr_lifecycle_saved_join_settle(bool have, uint32_t n, uint8_t phase) {
    znr_saved_join_settle(&pending_join, &joined_ops, have, n, phase);
}

void znr_lifecycle_saved_join_drop(void) {
    znr_saved_join_drop(&pending_join);
}

uint32_t znr_lifecycle_settings_busy(void) {
    L.stats.settings_probes++;
    uint32_t bits = 0;
    zwn_trial_t trial;
    // Any nonzero answer counts as a trial: the fail-closed reading.
    if (znx_wifi_trial(&trial) != 0) {
        bits |= ZNX_RADIO_PROBE_TRIAL;
    }
    if (zpv_writing() != 0) {
        bits |= ZNX_RADIO_PROBE_WRITING;
    }
    return bits;
}

znr_lifecycle_stats_t znr_lifecycle_stats(void) {
    return L.stats;
}

#else

// The gate is off: the file has no content. A declaration keeps the translation
// unit non-empty for strict C compilers.
typedef int znr_lifecycle_compiled_out_t;

#endif // ZNR_RADIO_LIFECYCLE
